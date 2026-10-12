"""A call driven by a plan.

The caller connects, listens, and does whatever the plan switches on (a barge-in, a backchannel)
by itself. A person can step into any call at any time: their words, a barge-in of their own, more
time, or ending it. Stepping in pauses the automatic tests that have not run yet, so a test is
never reported for a call the person changed.

Everything the caller says is recorded as an *injection*; every test ends in a *result*; the
overall verdict is the worst result. The reply's content is not judged here.
"""
import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from . import presets
from .channel import MAX_CALL_S, CommandChannel, validate_command
from .live import LivePump
from .mixed_speech import speak_mixed
from .observe import (agent_stopped, agent_utterance_ms, await_playout_end, await_reaction,
                      await_reply, await_reply_end)
from .playout import UTTERANCE_GAP_MS
from .plan import DEFAULT_AFTER_MS, Plan
from .record import describe_connection_error, failed, metrics as measure, r, record_outputs
from .session import Session
from .verifier import verify_backchannel, verify_barge_in

BACKCHANNEL_HOLD_S = 2.0
SEVERITY = ("fail", "invalid", "warn", "unverified", "skipped", "pass")    # worst first
_VERDICT_KEYS = ("status", "verified", "failure_reason", "stop_latency_ms", "signal_latency_ms")


def overall(results: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The worst result as the call's verdict; None when nothing was tested."""
    if not results:
        return None
    worst = min(results, key=lambda res: SEVERITY.index(res["status"]))
    verdict = {key: worst.get(key) for key in _VERDICT_KEYS}
    verdict["checks"] = worst.get("checks", [])
    return verdict


class SpeechFailed(Exception):
    """The caller's line could not be turned into speech."""


@dataclass
class Fired:
    fire: float
    end: float
    pcm: bytes
    speech_before: float
    text: str


def _skipped(test: str, reason: str) -> Dict[str, Any]:
    return {"test": test, "source": "auto", "status": "skipped", "verified": False,
            "failure_reason": reason, "stop_latency_ms": None, "signal_latency_ms": None, "checks": [],
            "fire_ms": None, "manual_overlap": False, "metrics": {}}


class Call:
    def __init__(self, req, plan: Plan, synth, s: Session, doc: Dict[str, Any],
                 channel: Optional[CommandChannel], pump: Optional[LivePump]) -> None:
        self.req, self.plan, self.synth, self.s, self.doc = req, plan, synth, s, doc
        self.channel, self.pump = channel, pump
        self.language = plan.language
        self.loop = asyncio.get_running_loop()
        self.began = self.loop.time()
        self.limit_s = float(req.max_duration_s if req.max_duration_s is not None else plan.length_s)
        self.human_seen = False       # any command arrived: someone is there
        self.human_active = False     # the person spoke: tests that have not run are paused
        self.stopping = False
        self.failed = False
        self.lock = asyncio.Lock()    # the caller never talks over itself
        self.results: List[Dict[str, Any]] = []
        self.last_manual: Optional[Fired] = None

    # ---- shared helpers ------------------------------------------------------------------

    def clock(self) -> Dict[str, Any]:
        return {"remaining_s": round(max(0.0, self.limit_s - (self.loop.time() - self.began)), 1),
                "limit_s": self.limit_s}

    def fail(self, message: str) -> None:
        failed(self.doc, message)
        self.failed = True

    async def _publish(self, event: Dict[str, Any]) -> None:
        if self.channel is None:
            return
        try:
            await self.channel.publish(event)
        except Exception:
            pass

    async def wait(self, pred, timeout: float) -> bool:
        """Wait for ``pred``. False if a person stepped in or the call is ending first; raises
        ``TimeoutError`` / ``ConnectionError`` like the session's own wait."""
        await self.s.wait_for(lambda: self.human_active or self.stopping or pred(), timeout=timeout)
        return not (self.human_active or self.stopping)

    async def prepare(self, text: str):
        """Turn a line into audio ahead of time, so firing it later costs no synthesis delay."""
        try:
            return await speak_mixed(self.synth, text, self.language, self.s.sr)
        except Exception as exc:
            raise SpeechFailed(str(exc) or "The caller's speech could not be synthesised.") from exc

    async def send(self, prepared, text: str, kind: str, source: str) -> Fired:
        s = self.s
        pcm, segments = prepared
        async with self.lock:
            speaking = s.bot_speech_ms() > 0
            speech_before = s.bot_speech_ms()
            fire = await s.send_audio(pcm, label=kind)
            end = s.now_ms()
        injection = {"kind": kind, "source": source, "text": text, "t_ms": r(fire),
                     "agent_speaking": speaking,
                     "languages": list(dict.fromkeys(seg["language"] for seg in segments)),
                     "segments": segments}
        self.doc["injections"].append(injection)
        await self._publish({"type": "injected", **injection})
        return Fired(fire=fire, end=end, pcm=pcm, speech_before=speech_before, text=text)

    async def speak(self, text: str, kind: str, source: str) -> Fired:
        return await self.send(await self.prepare(text), text, kind, source)

    def audible_now(self) -> bool:
        """Whether the agent can be heard right now, judged as the verifier will judge it: a pause between
        sentences longer than ``UTTERANCE_GAP_MS`` is silence, whatever the agent's own events say."""
        return self.s.playout.run_end_ms(self.s.now_ms(), UTTERANCE_GAP_MS) is not None

    def _note_fire(self, fired: Fired) -> None:
        self.doc["caller"].update(text=fired.text, fire_ms=r(fired.fire), end_ms=r(fired.end))

    def _skip(self, tests: List[str]) -> None:
        reason = "manually_steered" if self.human_active else "call_ended"
        self.results += [_skipped(test, reason) for test in tests]

    # ---- observing one interruption or acknowledgement -----------------------------------

    def _mark_overlap(self, result: Dict[str, Any], fire: float, until: float) -> None:
        result["manual_overlap"] = result["source"] == "auto" and any(
            inj["source"] == "human" and fire <= inj["t_ms"] <= until for inj in self.doc["injections"])

    async def observe_barge_in(self, fired: Fired, test: str, source: str) -> Dict[str, Any]:
        s, req = self.s, self.req
        sig = await await_reaction(s, fired.fire, req.reaction_timeout_s)
        if sig is not None:
            reply = await await_reply(s, sig.t_ms, req.reply_wait_s)
            if reply is not None:
                await await_reply_end(s, reply.t_ms, req.reply_wait_s)
                await await_playout_end(s, req.playout_wait_s)
        until = s.now_ms()
        verdict = verify_barge_in(
            fired.fire, s.playout, s.events, next_reply_ok=None, require_content=False,
            stop_window_ms=req.stop_window_ms, observed_until_ms=until)
        result = {"test": test, "source": source, **verdict.to_dict(), "fire_ms": r(fired.fire),
                  "manual_overlap": False,
                  "metrics": measure(s, verdict, sig, fired.fire, fired.end, fired.pcm,
                                     fired.speech_before, until)}
        self._mark_overlap(result, fired.fire, until)
        return result

    async def observe_backchannel(self, fired: Fired) -> Dict[str, Any]:
        s = self.s
        await asyncio.sleep(BACKCHANNEL_HOLD_S)
        until = s.now_ms()
        verdict = verify_backchannel(fired.fire, s.playout, s.events, hold_ms=BACKCHANNEL_HOLD_S * 1000)
        result = {"test": "backchannel", "source": "auto", **verdict.to_dict(), "fire_ms": r(fired.fire),
                  "manual_overlap": False,
                  "metrics": measure(s, verdict, None, fired.fire, fired.end, fired.pcm,
                                     fired.speech_before, until)}
        self._mark_overlap(result, fired.fire, until)
        return result

    # ---- the tests that run by themselves ------------------------------------------------

    async def reach_speaking(self, after_ms: int) -> str:
        """Get the agent to the point where it has talked ``after_ms`` and is still talking.

        A short greeting ends before that; the caller then asks the agent to say more (once) so
        there is a long answer to work with. Returns ``"ready"``, ``"paused"`` (a person stepped
        in, or the call is ending) or ``"failed"`` (the reason is recorded).
        """
        s, req = self.s, self.req
        reached = lambda: s.bot_speech_ms() >= after_ms and self.audible_now()  # noqa: E731
        try:
            if not await self.wait(lambda: reached() or agent_stopped(s), req.greeting_timeout_s):
                return "paused"
            if not reached() and not await self.wait(reached, req.followup_grace_s):
                return "paused"
            return "ready"
        except TimeoutError:
            if not agent_stopped(s):    # never started, or still talking in a way we cannot time
                self.fail(f"The agent did not start speaking within {req.greeting_timeout_s:.0f} s, so "
                          f"there was nothing to interrupt (it needs at least {after_ms} ms of speech).")
                return "failed"
        except ConnectionError as exc:
            self.fail(describe_connection_error(exc))
            return "failed"

        spoke_ms = agent_utterance_ms(s)
        try:
            await self.speak(presets.priming_line(self.language), "priming", "auto")
        except SpeechFailed as exc:
            self.fail(str(exc))
            return "failed"
        self.doc["caller"]["primed"] = True
        try:
            return "ready" if await self.wait(reached, req.prime_timeout_s) else "paused"
        except TimeoutError:
            self.fail(f"The agent's greeting lasted {spoke_ms:.0f} ms, shorter than the {after_ms} ms "
                      f"needed to interrupt it. The caller asked it to say more, but it did not "
                      f"speak for {after_ms} ms within {req.prime_timeout_s:.0f} s.")
        except ConnectionError as exc:
            self.fail(describe_connection_error(exc))
        return "failed"

    def _after_ms(self, test: str) -> int:
        if self.req.trigger_after_ms is not None:
            return self.req.trigger_after_ms
        return self.plan.barge_in.after_ms if test == "barge_in" else DEFAULT_AFTER_MS

    def _line(self, test: str) -> str:
        if test == "barge_in":
            return self.plan.barge_in.text or presets.interruption_line(self.language)
        return presets.acknowledgement_line(self.language)

    async def run_auto(self) -> None:
        tests = self.plan.enabled_tests()
        for index, test in enumerate(tests):
            if self.human_active or self.stopping:
                self._skip(tests[index:])
                return
            line = self._line(test)
            try:
                prepared = await self.prepare(line)      # while the agent talks, not when it is time to speak
            except SpeechFailed as exc:
                self.fail(str(exc))
                return
            state = await self.reach_speaking(self._after_ms(test))
            if state == "failed":
                return
            if state == "paused" or self.human_active or self.stopping:
                self._skip(tests[index:])
                return
            fired = await self.send(prepared, line, test, "auto")
            self.s.events.add(fired.fire, "testbot", "barge_in_fired")
            self._note_fire(fired)
            self.results.append(await (self.observe_barge_in(fired, "barge_in", "auto")
                                       if test == "barge_in" else self.observe_backchannel(fired)))

    # ---- a person steps in ---------------------------------------------------------------

    async def _handle(self, command: Dict[str, Any]) -> Optional[str]:
        """Carry out one command. Returns an ending reason, or None to carry on."""
        problem = validate_command(command)
        if problem:
            await self._publish({"type": "rejected", "reason": problem})
            return None
        kind = command["type"]
        if kind == "finish":
            return "finished"
        if kind == "extend":
            if self.limit_s + command["seconds"] > MAX_CALL_S:
                await self._publish({"type": "rejected", "reason":
                                     f"A call can be at most {MAX_CALL_S // 60} minutes long; this one is "
                                     f"already {self.limit_s / 60:.0f} minutes."})
                return None
            self.limit_s += command["seconds"]
            await self._publish({"type": "extended", "seconds": command["seconds"], "limit_s": self.limit_s})
            if self.pump is not None:
                await self.pump.publish_time()
            return None
        interrupting = kind == "interrupt"
        text = (command.get("text") or "").strip() if interrupting else command["text"].strip()
        if interrupting and not text:
            text = presets.interruption_line(self.language)
        try:
            fired = await self.speak(text, kind, "human")
        except SpeechFailed as exc:
            await self._publish({"type": "rejected", "reason": str(exc)})
            return None
        self.human_active = True
        if interrupting:
            self.s.events.add(fired.fire, "testbot", "barge_in_fired")
            self.last_manual = fired
            self._note_fire(fired)
        else:
            self.s.events.add(fired.fire, "testbot", "human_say", text=text)
        return None

    async def command_loop(self, auto: Optional["asyncio.Task"]) -> str:
        req = self.req
        last_activity = self.loop.time()
        if self.pump is not None:
            self.pump.time_source, self.pump.time_interval_s = self.clock, req.time_interval_s
            await self.pump.publish_time()
        while True:
            now = self.loop.time()
            auto_done = auto is None or auto.done()
            if self.failed:
                return "failed"
            if auto is not None and auto_done and not self.human_active:
                return "tests_complete"
            if self.s.close_info is not None and auto_done:
                return "hung_up"
            if now - self.began >= self.limit_s:
                return "max_duration"
            if self.human_seen and now - last_activity >= req.idle_timeout_s:
                return "idle"
            if self.channel is None:
                await asyncio.sleep(req.command_poll_s)
                continue
            command = await self.channel.next_command(req.command_poll_s)
            if command is None:
                continue
            self.human_seen = True
            reason = await self._handle(command)
            last_activity = self.loop.time()
            if reason:
                return reason


async def run_call(req, plan: Plan, synth, s: Session, doc: Dict[str, Any],
                   channel: Optional[CommandChannel], pump: Optional[LivePump]) -> None:
    call = Call(req, plan, synth, s, doc, channel, pump)
    auto = asyncio.create_task(call.run_auto()) if plan.enabled_tests() else None
    try:
        reason = await call.command_loop(auto)
    finally:
        call.stopping = True
    if auto is not None:      # let a test that is already being observed finish; the rest is skipped
        bound = req.reaction_timeout_s + 2 * req.reply_wait_s + req.playout_wait_s + BACKCHANNEL_HOLD_S + 5
        try:
            await asyncio.wait_for(asyncio.shield(auto), timeout=bound)
        except (asyncio.TimeoutError, Exception):
            auto.cancel()
    if call.failed:
        doc["ended_reason"] = "failed"
        return
    doc["ended_reason"] = reason

    if call.last_manual is not None:
        call.results.append(await call.observe_barge_in(call.last_manual, "manual_barge_in", "human"))
    elif reason in ("finished", "idle") and s.bot_speech_ms() == 0:
        await await_playout_end(s, req.playout_wait_s)       # generated, but not yet heard

    duration = s.now_ms()
    doc["results"] = call.results
    doc["verdict"] = overall(call.results)
    # The headline numbers describe an interruption if there was one (they are about the agent stopping).
    measured = [res["metrics"] for res in call.results if res.get("metrics")]
    headline = next((m for m in measured if m.get("stop_latency_ms") is not None),
                    measured[0] if measured else {"interrupted": False})
    doc["metrics"] = {**headline, "duration_ms": r(duration)}
    record_outputs(s, doc, duration, req.bins)
