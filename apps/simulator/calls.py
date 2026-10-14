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
from typing import Any, Dict, List, Optional, Tuple

from websockets.exceptions import ConnectionClosed

from . import audio, presets
from .channel import MAX_CALL_S, CommandChannel, validate_command
from .live import LivePump
from .mixed_speech import speak_mixed
from .observe import (agent_stopped, agent_utterance_ms, await_playout_end, await_reaction,
                      await_reply, await_reply_end)
from .playout import UTTERANCE_GAP_MS
from .channel import DEFAULT_AFTER_MS
from .plan import Plan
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


FOLLOW_UP_NOT_ANSWERED = {"no_reply": "The agent did not answer the follow-up question.",
                          "hung_up": "The agent hung up instead of answering the follow-up question."}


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
        self.barge_armed: Optional[Dict[str, Any]] = None    # the automatic barge-in, while it is ticked
        self.live_task: Optional["asyncio.Task"] = None
        self.responding = plan.respond                       # the caller replies after each agent turn
        self.responder_task: Optional["asyncio.Task"] = None
        self.pending: List["asyncio.Task"] = []              # measurements of a person's own barge-ins and follow-ups
        # Follow-up questions still to ask, in order (None: the generic question in the call's language).
        self.follow_ups: List[Optional[str]] = []
        self.follow_asked = 0                                # how many this round have been asked
        self.asking: Optional[Tuple[str, int]] = None        # the follow-up being spoken right now
        self.stopping = False
        self.failed = False
        self.lock = asyncio.Lock()    # the caller never talks over itself
        self.results: List[Dict[str, Any]] = []
        if plan.follow_up is not None:
            self._queue_follow_ups(list(plan.follow_up.questions))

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

    async def wait(self, pred, timeout: float, abort=None) -> bool:
        """Wait for ``pred``. False if the call is ending (or ``abort()`` becomes true) first; raises
        ``TimeoutError`` / ``ConnectionError`` like the session's own wait."""
        def stop() -> bool:
            return self.stopping or (abort is not None and abort())
        await self.s.wait_for(lambda: stop() or pred(), timeout=timeout)
        return not stop()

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

    async def _skip(self, tests: List[str]) -> None:
        for test in tests:
            await self.add_result(_skipped(test, "call_ended"))

    async def add_result(self, result: Dict[str, Any]) -> None:
        """Record a result and tell anyone watching, as soon as it is known."""
        self.results.append(result)
        await self._publish({"type": "result", "result": result})

    # ---- observing one interruption or acknowledgement -----------------------------------

    def _mark_overlap(self, result: Dict[str, Any], fire: float, until: float) -> None:
        """Flag a measurement during which the caller said something else: a person's words, or a second
        interruption, can change what the agent does."""
        others = [inj for inj in self.doc["injections"] if r(fire) < inj["t_ms"] <= until]
        result["manual_overlap"] = any(inj["source"] == "human" or result["source"] == "human" for inj in others)

    async def observe_barge_in(self, fired: Fired, test: str, source: str,
                               settle: bool = True) -> Dict[str, Any]:
        """Measure how the agent reacted. ``settle`` also lets the whole reply finish (and be heard)
        before measuring; a call that carries on afterwards does not need that."""
        s, req = self.s, self.req
        sig = await await_reaction(s, fired.fire, req.reaction_timeout_s)
        if sig is not None:
            reply = await await_reply(s, sig.t_ms, req.reply_wait_s)
            if reply is not None and settle:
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

    async def _cannot(self, message: str, soft: bool) -> str:
        """The agent cannot be brought to the point a test needs. A plan's test fails the call; a behaviour
        a person ticked only tells them, and tries again."""
        if soft:
            await self._publish({"type": "notice", "text": message})
        else:
            self.fail(message)
        return "failed"

    async def reach_speaking(self, after_ms: int, abort=None, soft: bool = False) -> str:
        """Get the agent to the point where it has talked ``after_ms`` and is still talking.

        A short greeting ends before that; the caller then asks the agent to say more (once) so
        there is a long answer to work with. Returns ``"ready"``, ``"paused"`` (``abort()`` became
        true, or the call is ending) or ``"failed"`` (the reason is recorded, or sent as a notice when
        ``soft``).
        """
        s, req = self.s, self.req
        reached = lambda: s.bot_speech_ms() >= after_ms and self.audible_now()  # noqa: E731
        try:
            if not await self.wait(lambda: reached() or agent_stopped(s), req.greeting_timeout_s, abort):
                return "paused"
            if not reached() and not await self.wait(reached, req.followup_grace_s, abort):
                return "paused"
            return "ready"
        except TimeoutError:
            if not agent_stopped(s):    # never started, or still talking in a way we cannot time
                return await self._cannot(
                    f"The agent did not start speaking within {req.greeting_timeout_s:.0f} s, so there was "
                    f"nothing to interrupt (it needs at least {after_ms} ms of speech).", soft)
        except ConnectionError as exc:
            return await self._cannot(describe_connection_error(exc), soft)

        spoke_ms = agent_utterance_ms(s)
        if not self.responding:      # a replying caller will bring the next agent turn itself
            try:
                await self.speak(presets.priming_line(self.language), "priming", "auto")
            except SpeechFailed as exc:
                return await self._cannot(str(exc), soft)
            self.doc["caller"]["primed"] = True
        try:
            return "ready" if await self.wait(reached, req.prime_timeout_s, abort) else "paused"
        except TimeoutError:
            return await self._cannot(
                f"The agent's last turn lasted {spoke_ms:.0f} ms, shorter than the {after_ms} ms needed to "
                f"interrupt it. The caller asked it to say more, but it did not speak for {after_ms} ms "
                f"within {req.prime_timeout_s:.0f} s.", soft)
        except ConnectionError as exc:
            return await self._cannot(describe_connection_error(exc), soft)

    def _after_ms(self, test: str) -> int:
        if self.req.trigger_after_ms is not None:
            return self.req.trigger_after_ms
        return self.plan.barge_in.after_ms if test == "barge_in" else DEFAULT_AFTER_MS

    def _line(self, test: str) -> str:
        if test == "barge_in":
            return self.plan.barge_in.text or presets.interruption_line(self.language)
        return presets.acknowledgement_line(self.language)

    async def run_auto(self) -> None:
        """The plan's own tests, one after another, each once."""
        tests = self.plan.timed_tests()
        for index, test in enumerate(tests):
            if self.stopping:
                await self._skip(tests[index:])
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
            if state == "paused" or self.stopping:
                await self._skip(tests[index:])
                return
            fired = await self.send(prepared, line, test, "auto")
            self.s.events.add(fired.fire, "testbot", "barge_in_fired")
            self._note_fire(fired)
            await self.add_result(await (self.observe_barge_in(fired, "barge_in", "auto")
                                         if test == "barge_in" else self.observe_backchannel(fired)))

    async def run_live_barge_in(self) -> None:
        """The automatic barge-in a person ticked during the call: interrupt every agent turn that lasts
        long enough, until it is unticked. Each interruption has its own result."""
        while self.barge_armed is not None and not self.stopping:
            cfg = self.barge_armed
            line = cfg["text"] or presets.interruption_line(self.language)
            try:
                prepared = await self.prepare(line)
            except SpeechFailed as exc:
                await self._publish({"type": "notice", "text": str(exc)})
                await self._set_barge_in(None)
                return
            state = await self.reach_speaking(cfg["after_ms"], abort=lambda: self.barge_armed is not cfg,
                                              soft=True)
            if state == "paused":
                continue                                  # unticked, or the settings changed: start over
            if state == "failed":
                await asyncio.sleep(1.0)                  # the person was told; try again shortly
                continue
            fired = await self.send(prepared, line, "barge_in", "auto")
            self.s.events.add(fired.fire, "testbot", "barge_in_fired")
            self._note_fire(fired)
            await self.add_result(await self.observe_barge_in(fired, "barge_in", "auto", settle=False))

    async def _set_barge_in(self, cfg: Optional[Dict[str, Any]]) -> None:
        self.barge_armed = cfg
        await self._publish({"type": "armed", "behaviour": "barge_in", "on": cfg is not None,
                             **({"after_ms": cfg["after_ms"], "text": cfg["text"]} if cfg else {})})

    async def _observe_manual(self, fired: Fired) -> None:
        await self.add_result(await self.observe_barge_in(fired, "manual_barge_in", "human", settle=False))

    # ---- replying to the agent, so the call goes on ---------------------------------------

    def _agent_turn(self, stopped_at: float) -> "tuple[float, bool]":
        """When the agent's turn that stopped at ``stopped_at`` began, and whether it ended on its own, as
        opposed to being cut off or answering the caller (the agent replies to the caller itself; the
        caller must not talk over that)."""
        s = self.s
        starts = [e.t_ms for e in s.events.find("bot_started_speaking", source="bot") if e.t_ms <= stopped_at]
        began = starts[-1] if starts else 0.0
        if any(began <= inj["t_ms"] <= stopped_at for inj in self.doc["injections"]):
            return began, False
        return began, not any(began <= e.t_ms <= stopped_at + 300
                              for e in s.events.find("clear_received", source="bot"))

    def _is_answer(self, began: float) -> bool:
        """Whether an agent turn that began at ``began`` answers the caller, not just greets: the caller had
        already said something."""
        return any(inj["t_ms"] <= began for inj in self.doc["injections"])

    def _heard_all(self) -> bool:
        end = self.s.playout.last_audible_end_ms()
        return self.s.bot_speech_ms() == 0 and (end is None or self.s.now_ms() >= end)

    async def run_responder(self) -> None:
        """Reply once after each agent turn that ends on its own, like a person on the phone. Without it a
        silent caller makes the agent's idle handling hang up after about half a minute."""
        s, req = self.s, self.req
        stops = lambda: s.events.find("bot_stopped_speaking", source="bot")  # noqa: E731
        handled, n = 0, 0
        while self.responding and not self.stopping:
            try:
                ok = await self.wait(lambda: len(stops()) > handled and self._heard_all(),
                                     timeout=self.limit_s + 60, abort=lambda: not self.responding)
            except (TimeoutError, ConnectionError):
                return
            if not ok:
                continue
            ended = stops()[handled:]
            handled += len(ended)
            began, by_itself = self._agent_turn(ended[-1].t_ms)
            if not by_itself:
                continue
            await asyncio.sleep(req.reply_delay_s)           # a person takes a moment before answering
            if not self.responding or self.stopping or not self._heard_all():
                continue                                     # the agent carried on, or the call is ending
            if self.follow_ups and self._is_answer(began):
                if not await self._ask_follow_up():
                    return
                continue
            line = (presets.priming_line if n % 2 == 0 else presets.continue_line)(self.language)
            try:
                fired = await self.speak(line, "reply", "auto")
            except SpeechFailed as exc:
                await self._publish({"type": "notice", "text": str(exc)})
                await self._set_responding(False)
                return
            self._note_fire(fired)
            n += 1

    async def _set_responding(self, on: bool) -> None:
        self.responding = on
        await self._publish({"type": "armed", "behaviour": "respond", "on": on})
        if on and (self.responder_task is None or self.responder_task.done()):
            self.responder_task = asyncio.create_task(self.run_responder())

    # ---- follow-up questions ---------------------------------------------------------------

    def _queue_follow_ups(self, questions: List[str]) -> None:
        """Start a round of follow-up questions; none given means one general question."""
        self.follow_ups = list(questions) or [None]
        self.follow_asked = 0

    async def _publish_follow_up_state(self, on: bool, questions: Optional[List[str]] = None) -> None:
        await self._publish({"type": "armed", "behaviour": "follow_up", "on": on,
                             **({"questions": questions or []} if on else {})})

    async def _set_follow_ups(self, on: bool, questions: Optional[List[str]] = None) -> None:
        if on:
            self._queue_follow_ups([q.strip() for q in questions or []])
        else:
            self.follow_ups = []
        await self._publish_follow_up_state(on, [q.strip() for q in questions or []])

    async def _ask_follow_up(self) -> bool:
        """Ask the next follow-up question and measure whether the agent answers it. False: the responder
        cannot go on (the caller's voice failed, or the agent hung up)."""
        question = self.follow_ups[0] or presets.followup_line(self.language)
        index = self.follow_asked
        try:
            prepared = await self.prepare(question)
            self.asking = (question, index)      # if the call ends while this is spoken, run_call knows why
            fired = await self.send(prepared, question, "follow_up", "auto")
        except SpeechFailed as exc:
            self.asking = None
            await self._publish({"type": "notice", "text": str(exc)})
            await self._set_responding(False)
            return False
        except (ConnectionError, ConnectionClosed):
            self.asking = None
            await self.add_result(self._follow_up_result(question, index, None, None, "hung_up"))
            await self._consume_follow_up()
            return False
        self.asking = None
        await self._consume_follow_up()
        self._note_fire(fired)
        self.pending.append(asyncio.create_task(self._observe_follow_up(fired, question, index)))
        return True

    async def _consume_follow_up(self) -> None:
        """A question has been asked; when it was the last, tell the page the round is over."""
        if self.follow_ups:
            self.follow_ups.pop(0)
        self.follow_asked += 1
        if not self.follow_ups:
            await self._publish_follow_up_state(False)

    def _follow_up_result(self, question: str, index: int, fired: Optional[Fired], reply,
                          reason: Optional[str]) -> Dict[str, Any]:
        s = self.s
        replied = reply is not None
        until = s.now_ms()
        result = {
            "test": "follow_up", "source": "auto", "status": "pass" if replied else "fail",
            "verified": replied, "failure_reason": reason, "stop_latency_ms": None, "signal_latency_ms": None,
            "checks": [{"name": "agent_replied", "passed": replied,
                        "detail": (f"The agent started answering at {reply.t_ms:.0f} ms." if replied
                                   else FOLLOW_UP_NOT_ANSWERED[reason])}],
            "fire_ms": r(fired.fire) if fired else None, "manual_overlap": False,
            "question": question, "index": index,
            "metrics": {
                "stop_latency_ms": None, "signal_latency_ms": None, "interrupted": False,
                "reply_started": replied,
                "reply_latency_ms": r(max(0.0, reply.t_ms - fired.end)) if replied and fired else None,
                "caller_utterance_ms": r(audio.pcm_ms(fired.pcm, s.sr)) if fired else None,
                "agent_speech_before_ms": r(fired.speech_before) if fired else None,
                "duration_ms": r(until),
            },
        }
        if fired is not None:
            self._mark_overlap(result, fired.fire, until)
        return result

    async def _observe_follow_up(self, fired: Fired, question: str, index: int) -> None:
        reply = await await_reply(self.s, fired.fire, self.req.reply_wait_s)
        reason = None if reply is not None else ("hung_up" if self.s.close_info is not None else "no_reply")
        await self.add_result(self._follow_up_result(question, index, fired, reply, reason))

    def _follow_ups_settled(self) -> bool:
        return not self.follow_ups and all(task.done() for task in self.pending)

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
        if kind == "respond":
            await self._set_responding(command["on"])
            if not command["on"] and self.follow_ups:      # a follow-up follows an answer the caller asked for
                await self._set_follow_ups(False)
            return None
        if kind == "follow_up":
            if command["on"] and not self.responding:
                await self._publish({"type": "rejected", "reason":
                                     "Follow-up questions need the caller to reply to the agent. "
                                     "Switch on \"Reply to the agent\" first."})
                return None
            await self._set_follow_ups(command["on"], command.get("questions"))
            return None
        if kind == "barge_in":
            if command["on"]:
                await self._set_barge_in({"after_ms": command.get("after_ms", DEFAULT_AFTER_MS),
                                          "text": (command.get("text") or "").strip() or None})
                if self.live_task is None or self.live_task.done():
                    self.live_task = asyncio.create_task(self.run_live_barge_in())
            else:
                await self._set_barge_in(None)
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
        if interrupting:
            self.s.events.add(fired.fire, "testbot", "barge_in_fired")
            self._note_fire(fired)
            self.pending.append(asyncio.create_task(self._observe_manual(fired)))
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
            testing = auto is not None or self.plan.follow_up is not None
            if testing and auto_done and self._follow_ups_settled() and not self.human_seen \
                    and self.barge_armed is None:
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
    await call._publish({"type": "armed", "behaviour": "respond", "on": plan.respond})
    if plan.follow_up is not None:
        await call._publish_follow_up_state(True, list(plan.follow_up.questions))
    if plan.respond:
        call.responder_task = asyncio.create_task(call.run_responder())
    auto = asyncio.create_task(call.run_auto()) if plan.timed_tests() else None
    try:
        reason = await call.command_loop(auto)
    finally:
        call.stopping = True
    call.barge_armed = None
    call.responding = False
    if call.responder_task is not None and not call.responder_task.done():
        call.responder_task.cancel()
    if auto is not None:      # let a test that is already being observed finish; the rest is skipped
        bound = req.reaction_timeout_s + 2 * req.reply_wait_s + req.playout_wait_s + BACKCHANNEL_HOLD_S + 5
        try:
            await asyncio.wait_for(asyncio.shield(auto), timeout=bound)
        except (asyncio.TimeoutError, Exception):
            auto.cancel()
    # measurements already under way (a person's barge-ins, the ticked barge-in's last one) finish first
    unfinished = [t for t in [call.live_task, *call.pending] if t is not None and not t.done()]
    if unfinished:
        _, still = await asyncio.wait(unfinished, timeout=req.reaction_timeout_s + req.reply_wait_s + 5)
        for task in still:
            task.cancel()
    if call.failed:
        doc["ended_reason"] = "failed"
        return
    doc["ended_reason"] = reason
    if call.asking is not None and reason == "hung_up":      # the agent hung up while the question was spoken
        question, index = call.asking
        await call.add_result(call._follow_up_result(question, index, None, None, "hung_up"))
        await call._consume_follow_up()
        call.asking = None
    for index, question in enumerate(call.follow_ups, start=call.follow_asked):     # never reached an answer
        await call.add_result({**_skipped("follow_up", "call_ended"), "index": index,
                               "question": question or presets.followup_line(call.language)})
    call.follow_ups = []

    if reason in ("finished", "idle") and s.bot_speech_ms() == 0:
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
