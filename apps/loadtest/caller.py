"""One simulated caller: dial the callee over WSS, speak the script, keep what it says back.

The caller behaves like a phone endpoint. A single 20 ms pump sends one frame per tick (the
next piece of the current question, or silence) and takes one frame from the audio the agent
has sent, so the recording is aligned by construction and memory does not grow with the
length of the call. Everything else (waiting for the answer, collecting transcripts) reads
the events the callee reports.

It never judges an answer; it only measures when it arrived and keeps what was said.
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import websockets

from apps.simulator import protocol
from apps.simulator.codec import mulaw_decode
from apps.simulator.events import Clock
from apps.simulator.session import TOKEN_HEADER

from . import pipecat_wire
from .config import LoadTestConfig
from .recorder import StereoRecorder
from .script import Question
from .speech import FRAME_MS, SpeechBank

# what a browser agent sends once it has understood the caller (see pipecat_wire.event_of)
HEARD_KINDS = frozenset({"transcript_user", "user_transcript", "user_llm_text"})

FRAME_S = FRAME_MS / 1000
LATE_TICK_MS = 50          # a tick this late counts as the generator falling behind
RESYNC_MS = 200            # further behind than this: skip ahead instead of bursting
_CONTENT_TYPE = {"audio/x-mulaw": "mulaw", "audio/x-l16": "l16"}

# outcomes
COMPLETED, HUNG_UP, DROPPED, UNRESPONSIVE = "completed", "hung_up", "dropped", "unresponsive"
CONNECT_FAILED, HANDSHAKE_FAILED, STOPPED, TIME_LIMIT, ERROR = (
    "connect_failed", "handshake_failed", "stopped", "time_limit", "error")
# these count against the callee in the error rate; a callee that politely ends the call
# (hung_up), a configured time limit and an operator stop do not
FAILED_OUTCOMES = frozenset({DROPPED, UNRESPONSIVE, CONNECT_FAILED, HANDSHAKE_FAILED, ERROR})


@dataclass
class QuestionResult:
    position: int                         # order within this call (0-based)
    index: int                            # index in the script
    question: str
    language: str
    status: str                           # answered | no_answer | unheard | stalled | call_ended | stopped
    asked_wall: float = 0.0               # epoch seconds when the question started
    ask_ms: float = 0.0                   # call clock (ms since the call object was made)
    reply_start_ms: Optional[float] = None     # call clock when the agent's answer began
    reply_latency_ms: Optional[float] = None   # end of question -> agent starts speaking
    first_audio_ms: Optional[float] = None     # end of question -> first agent audio
    answer_ms: Optional[float] = None          # agent starts -> answer finished playing
    answer_audio_ms: Optional[float] = None    # audio actually received for the answer
    max_gap_ms: float = 0.0               # longest silence inside the answer while the agent was "speaking"
    early_reply: bool = False             # the agent began before the question had ended
    answer_text: str = ""
    understood_text: str = ""
    interrupted: bool = False
    # the callee's own time to first byte for this question, in ms (pipecat route only)
    server_stt_ms: Optional[float] = None
    server_llm_ms: Optional[float] = None
    server_tts_ms: Optional[float] = None


@dataclass
class CallResult:
    call_id: str
    caller_no: int
    outcome: str = ""
    reason: str = ""
    close_code: Optional[int] = None
    start_wall: float = 0.0
    connected_wall: Optional[float] = None
    end_wall: float = 0.0
    connect_ms: Optional[float] = None
    handshake_ms: Optional[float] = None
    greeting_ms: Optional[float] = None
    greeting_text: str = ""
    questions_planned: int = 0
    questions_asked: int = 0
    questions_answered: int = 0
    questions: List[QuestionResult] = field(default_factory=list)
    ticks: int = 0
    late_ticks: int = 0
    max_lag_ms: float = 0.0
    agent_gap_ms: float = 0.0
    dropped_frames: int = 0
    recording: Optional[str] = None
    recording_bytes: int = 0
    recording_truncated: bool = False

    @property
    def failed(self) -> bool:
        return self.outcome in FAILED_OUTCOMES

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class _AgentAudio:
    """What the agent has sent that has not yet been 'played'. Cleared by ``clearAudio``."""

    def __init__(self, keep_pcm: bool):
        self.keep = keep_pcm
        self.samples = 0
        self._buf = bytearray()

    def push(self, samples: int, pcm: bytes) -> None:
        self.samples += samples
        if self.keep:
            self._buf += pcm

    def pull(self, samples: int) -> bytes:
        take = min(samples, self.samples)
        self.samples -= take
        if not self.keep:
            return b""
        out = bytes(self._buf[: take * 2])
        del self._buf[: take * 2]
        return out

    def clear(self) -> None:
        self.samples = 0
        self._buf.clear()


class LoadCaller:
    def __init__(self, cfg: LoadTestConfig, bank: SpeechBank, questions: List[Question], *,
                 call_id: str, caller_no: int, url: str, token: Optional[str] = None,
                 call_dir: Optional[Path] = None, record_cap_bytes: int = 0,
                 on_question: Optional[Callable[[QuestionResult], None]] = None,
                 on_connected: Optional[Callable[[], None]] = None,
                 stop: Optional[asyncio.Event] = None):
        self.cfg, self.bank, self.questions = cfg, bank, questions
        self.call_id, self.caller_no, self.url, self.token = call_id, caller_no, url, token
        self.call_dir = Path(call_dir) if call_dir else None
        self.record_cap_bytes = record_cap_bytes
        self.on_question, self.on_connected = on_question, on_connected
        self.stop = stop or asyncio.Event()
        self.clock = Clock()
        self.result = CallResult(call_id=call_id, caller_no=caller_no,
                                 questions_planned=0 if cfg.call_duration_s else len(questions))
        self._duration_reached = False
        self._deadline_hit = False          # the hard hang-up time arrived (hang_up_on_time)
        self._deadline_handle = None
        self._last_rx_t = 0.0          # call clock of the last thing the callee sent (audio or message)
        self._stalled = False
        self._frame_samples = int(bank.sr * FRAME_MS / 1000)
        self._pipecat = bank.codec == pipecat_wire.PIPECAT      # protobuf + RTVI instead of JSON events
        self._stage_ms: List[Tuple[float, str, float]] = []     # (t_ms, stt|llm|tts, ttfb ms) from the callee
        self._recording = cfg.record == "stereo" and self.call_dir is not None
        self._agent = _AgentAudio(keep_pcm=self._recording)
        self._rec: Optional[StereoRecorder] = None
        self._ws: Any = None
        self._tasks: List[asyncio.Task] = []
        self._closed = asyncio.Event()
        self._changed = asyncio.Event()
        # what the receiver saw: (t_ms, kind, text, flag)
        self._log: List[Tuple[float, str, str, bool]] = []
        self._bot_speaking = False
        self._last_audio_t: Optional[float] = None
        self._rx_samples = 0
        self._start_sent_t = 0.0
        # the question being sent
        self._tx: Optional[Any] = None
        self._tx_i = 0
        self._tx_start_t: Optional[float] = None
        self._tx_end_t: Optional[float] = None
        # agent-gap tracking (silence while the agent is mid-answer)
        self._gap_run_ms = 0.0
        self._gap_max_ms = 0.0
        self._speech_end_t = 0.0

    # ------------------------------------------------------------------ helpers
    def _note(self, kind: str, text: str = "", flag: bool = False) -> None:
        self._log.append((self.clock.ms(), kind, text, flag))
        self._changed.set()

    def _stopping(self) -> bool:
        """The operator stopped the run, or this call's own hang-up time arrived."""
        return self.stop.is_set() or self._deadline_hit

    def _on_deadline(self) -> None:
        self._deadline_hit = self._duration_reached = True
        self._changed.set()

    async def _wait(self, pred: Callable[[], bool], timeout: float) -> bool:
        """Wait until ``pred`` holds. Returns early (with ``pred()``) if the call closes or stops."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if pred():
                return True
            if self._closed.is_set() or self._stopping():
                return False
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            self._changed.clear()
            if pred():
                return True
            try:
                await asyncio.wait_for(self._changed.wait(), min(remaining, 0.25))
            except asyncio.TimeoutError:
                pass

    async def _pause(self, seconds: float) -> None:
        await self._wait(lambda: False, seconds)

    def _first(self, kind: str, since_idx: int, after_ms: float) -> Optional[Tuple[float, str, str, bool]]:
        for entry in self._log[since_idx:]:
            if entry[1] == kind and entry[0] >= after_ms:
                return entry
        return None

    # ------------------------------------------------------------------ connection
    async def _connect(self) -> bool:
        cfg, res = self.cfg, self.result
        headers = {TOKEN_HEADER: self.token} if self.token else None
        if self._pipecat:
            headers = None          # the browser-call route takes no token
        t0 = time.monotonic()
        try:
            self._ws = await websockets.connect(
                self.url, open_timeout=cfg.connect_timeout_s, max_size=None,
                additional_headers=headers, compression=None, ping_interval=None,
                close_timeout=3)
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
            res.outcome, res.reason = CONNECT_FAILED, f"{type(e).__name__}: {e}"[:200]
            return False
        res.connect_ms = (time.monotonic() - t0) * 1000
        if self._pipecat:
            # no handshake: the agent starts its greeting as soon as the socket is open
            self._start_sent_t = self.clock.ms()
            res.connected_wall = time.time()
            return True
        try:
            self._start_sent_t = self.clock.ms()
            t1 = time.monotonic()
            await self._ws.send(protocol.start_msg(self.call_id, f"stream-{self.call_id}"))
            hello = await asyncio.wait_for(self._await_hello(), cfg.handshake_timeout_s)
        except asyncio.TimeoutError:
            res.outcome, res.reason = HANDSHAKE_FAILED, f"no simulator_start within {cfg.handshake_timeout_s:.0f}s"
            await self._hard_close()
            return False
        except (websockets.WebSocketException, OSError, ConnectionError) as e:
            code = getattr(self._ws, "close_code", None)
            res.close_code = code
            reason = getattr(self._ws, "close_reason", "") or f"{type(e).__name__}"
            res.outcome, res.reason = HANDSHAKE_FAILED, f"closed before simulator_start ({code}: {reason})"[:200]
            await self._hard_close()
            return False
        res.handshake_ms = (time.monotonic() - t1) * 1000
        if hello.codec != self.bank.codec or hello.sample_rate != self.bank.sr:
            res.outcome = HANDSHAKE_FAILED
            res.reason = (f"callee announced {hello.codec}/{hello.sample_rate}, "
                          f"speech was prepared for {self.bank.codec}/{self.bank.sr}")
            await self._hard_close()
            return False
        res.connected_wall = time.time()
        return True

    async def _await_hello(self) -> protocol.Msg:
        async for raw in self._ws:
            m = protocol.parse_downlink(raw)
            if m.kind == "simulator_start":
                return m
        raise ConnectionError("connection closed before simulator_start")

    async def _hard_close(self) -> None:
        try:
            await self._ws.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ tasks
    def _on_agent_audio(self, t: float, samples: int, pcm: bytes) -> None:
        if self._last_audio_t is None or t - self._last_audio_t > 300:
            self._log.append((t, "audio_burst", "", False))
            self._changed.set()
        self._last_audio_t = t
        self._rx_samples += samples
        self._agent.push(samples, pcm if self._recording else b"")

    def _on_pipecat(self, raw: Any, t: float) -> None:
        if isinstance(raw, str):
            return
        d = pipecat_wire.decode(raw)
        if d is None:
            return
        if d.kind == "audio":
            if d.sample_rate != self.bank.sr or d.channels != 1 or len(d.pcm) < 2:
                self.result.dropped_frames += 1
                return
            self._on_agent_audio(t, len(d.pcm) // 2, d.pcm)
        elif d.kind == "interruption":
            self._agent.clear()
            self._note("clear")
        elif d.kind == "message":
            msg = pipecat_wire.parse_message(d.text)
            if msg is None:
                return
            for stage, ms in pipecat_wire.stage_timings(msg):
                self._stage_ms.append((t, stage, ms))
            ev = pipecat_wire.event_of(msg)
            if ev is None:
                return
            kind, text, flag = ev
            if kind == "bot_started_speaking":
                self._bot_speaking = True
            elif kind == "bot_stopped_speaking":
                self._bot_speaking = False
            self._note(kind, text, flag)

    async def _receive(self) -> None:
        bank = self.bank
        mulaw = bank.codec == "mulaw"
        try:
            async for raw in self._ws:
                t = self.clock.ms()
                self._last_rx_t = t
                if self._pipecat:
                    self._on_pipecat(raw, t)
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                ev = obj.get("event")
                if ev in ("playAudio", "media"):
                    media = obj.get("media") or {}
                    wire = _CONTENT_TYPE.get(media.get("contentType"))
                    rate = media.get("sampleRate") or (8000 if wire == "mulaw" else 16000)
                    if wire != bank.codec or rate != bank.sr or not media.get("payload"):
                        self.result.dropped_frames += 1
                        continue
                    try:
                        data = base64.b64decode(media["payload"])
                    except ValueError:
                        self.result.dropped_frames += 1
                        continue
                    samples = len(data) if mulaw else len(data) // 2
                    pcm = (mulaw_decode(data) if mulaw else data) if self._recording else b""
                    self._on_agent_audio(t, samples, pcm)
                elif ev in ("clearAudio", "clear"):
                    self._agent.clear()
                    self._note("clear")
                elif ev == "bot_event":
                    name = obj.get("name") or ""
                    if name == "bot_started_speaking":
                        self._bot_speaking = True
                    elif name == "bot_stopped_speaking":
                        self._bot_speaking = False
                    self._note(name, str(obj.get("text") or "") if name == "user_transcript" else "")
                elif ev == "transcript":
                    role = obj.get("role")
                    if role in ("assistant", "user"):
                        self._note(f"transcript_{role}", str(obj.get("content") or ""),
                                   bool(obj.get("interrupted")))
        except asyncio.CancelledError:
            raise
        except Exception:
            pass   # the connection ended; the close code is read below
        finally:
            self._closed.set()
            self._changed.set()

    def _next_frame(self) -> Tuple[str, bytes]:
        tx = self._tx
        if tx is not None and self._tx_i < len(tx.messages):
            i = self._tx_i
            if i == 0:
                self._tx_start_t = self.clock.ms()
            self._tx_i += 1
            frame = (tx.messages[i], tx.pcm[i] if tx.pcm else b"")
            if self._tx_i == len(tx.messages):
                self._tx_end_t = self.clock.ms() + FRAME_MS
                self._changed.set()
            return frame
        return self.bank.silence_msg, self.bank.silence_pcm if self._recording else b""

    async def _pump(self) -> None:
        res = self.result
        now = time.monotonic
        next_t = now()
        while not self._closed.is_set():
            next_t += FRAME_S
            delay = next_t - now()
            if delay > 0:
                await asyncio.sleep(delay)
            lag_ms = max(0.0, (now() - next_t) * 1000)
            res.ticks += 1
            res.max_lag_ms = max(res.max_lag_ms, lag_ms)
            if lag_ms > LATE_TICK_MS:
                res.late_ticks += 1
            if lag_ms > RESYNC_MS:
                next_t = now()     # do not burst to catch up
            msg, caller_pcm = self._next_frame()
            try:
                await self._ws.send(msg)
            except Exception:
                break
            had_audio = self._agent.samples > 0
            agent_pcm = self._agent.pull(self._frame_samples)
            if self._bot_speaking and not had_audio:
                self._gap_run_ms += FRAME_MS
                self._gap_max_ms = max(self._gap_max_ms, self._gap_run_ms)
                res.agent_gap_ms += FRAME_MS
            else:
                self._gap_run_ms = 0.0
            if had_audio and self._agent.samples == 0:
                self._changed.set()       # the last of the agent's audio has just played
            if self._rec is not None:
                self._rec.write(caller_pcm, agent_pcm)
        self._closed.set()
        self._changed.set()

    # ------------------------------------------------------------------ the conversation
    def _agent_idle(self) -> bool:
        return not self._bot_speaking and self._agent.samples == 0

    def _silent_too_long(self) -> bool:
        """The callee is mid-answer yet has sent nothing at all for ``answer_stall_s``: it has stalled."""
        return (not self._closed.is_set() and not self._agent_idle()
                and self.clock.ms() - self._last_rx_t > self.cfg.answer_stall_s * 1000)

    async def _await_end_of_speech(self, timeout: float) -> bool:
        """Wait for the agent to stop AND for its audio to finish playing, then a short settle
        (which also lets the turn's transcript arrive). False if it ran past ``timeout`` or stalled
        (it sent nothing for ``answer_stall_s`` while it was still speaking)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if not await self._wait(lambda: self._agent_idle() or self._silent_too_long(),
                                    max(0.0, deadline - loop.time())) or not self._agent_idle():
                self._speech_end_t = self.clock.ms()
                if self._silent_too_long():
                    self._stalled = True
                return self._agent_idle()
            self._speech_end_t = self.clock.ms()
            mark = len(self._log)
            await self._pause(self.cfg.answer_settle_s)
            if self._closed.is_set() or self._stopping():
                return True
            if self._agent_idle() and not any(e[1] == "bot_started_speaking" for e in self._log[mark:]):
                return True

    async def _await_greeting(self) -> None:
        res = self.result
        started = await self._wait(
            lambda: any(e[1] in ("bot_started_speaking", "audio_burst") for e in self._log),
            self.cfg.greeting_timeout_s)
        if not started:
            return
        first = next(e for e in self._log if e[1] in ("bot_started_speaking", "audio_burst"))
        res.greeting_ms = first[0] - self._start_sent_t
        await self._await_end_of_speech(self.cfg.answer_max_s)

    async def _ask(self, position: int, q: Question) -> QuestionResult:
        cfg = self.cfg
        utt = self.bank.utterance(q)
        qr = QuestionResult(position=position, index=q.index, question=q.text, language=q.language,
                            status="answered")
        mark = len(self._log)
        self._gap_run_ms = self._gap_max_ms = 0.0
        self._tx_start_t = self._tx_end_t = None
        self._tx_i = 0
        self._tx = utt
        qr.asked_wall = time.time()
        sent = await self._wait(lambda: self._tx_end_t is not None, utt.total_ms / 1000 + 15)
        self._tx = None
        if not sent:
            qr.status = "stopped" if self._stopping() else "call_ended"
            return qr
        ask_start, ask_end = self._tx_start_t or self._tx_end_t, self._tx_end_t
        qr.ask_ms = ask_start
        rx_at_end = self._rx_samples
        started = await self._wait(
            lambda: self._first("bot_started_speaking", mark, ask_start) is not None
            or self._first("audio_burst", mark, ask_start) is not None, cfg.answer_timeout_s)
        if not started:
            qr.status = "stopped" if self._stopping() else ("call_ended" if self._closed.is_set() else "no_answer")
            return qr
        for kind in ("bot_started_speaking", "audio_burst"):
            # the agent's event and its first audio travel separately; give the other a moment
            if self._first(kind, mark, ask_start) is None:
                await self._wait(lambda k=kind: self._first(k, mark, ask_start) is not None, 0.5)
        began = self._first("bot_started_speaking", mark, ask_start)
        burst = self._first("audio_burst", mark, ask_start)
        if began is not None:
            qr.reply_latency_ms = max(0.0, began[0] - ask_end)
            qr.early_reply = began[0] < ask_end
        if burst is not None:
            qr.first_audio_ms = max(0.0, burst[0] - ask_end)
        first_t = min(e[0] for e in (began, burst) if e is not None)
        qr.ask_ms, qr.reply_start_ms = ask_start, first_t
        ended = await self._await_end_of_speech(cfg.answer_max_s)
        qr.answer_ms = max(0.0, self._speech_end_t - first_t)
        qr.answer_audio_ms = (self._rx_samples - rx_at_end) / self.bank.sr * 1000
        qr.max_gap_ms = self._gap_max_ms
        if self._closed.is_set() and not self._agent_idle():
            qr.status = "call_ended"
        elif not ended and not self._stopping():
            qr.status = "stalled"      # the answer never finished: it is not an answer
        elif self._pipecat and not self._heard(mark, ask_start, first_t):
            qr.status = "unheard"      # it spoke, but never said it heard the question: an idle prompt or a late greeting
        return qr

    def _heard(self, mark: int, since_ms: float, until_ms: float) -> bool:
        """Did the callee say, before it began to speak, that it had understood something?"""
        return any(e[1] in HEARD_KINDS and since_ms <= e[0] <= until_ms for e in self._log[mark:])

    def _attach_texts(self) -> None:
        """Give each question the agent's words, once the whole call has been heard.

        A turn's text is reported when the turn ends, so it can arrive a little late; assigning
        by time after the call (rather than by what had arrived when the question ended) keeps
        every answer with the question that caused it.
        """
        qs = self.result.questions
        replies = [(i, qr.reply_start_ms) for i, qr in enumerate(qs) if qr.reply_start_ms is not None]
        # A question whose speech never started (the call ended first) has no ask time: its 0.0 would be
        # earlier than every event and it would take the text of all the questions before it.
        asks = [(i, qr.ask_ms) for i, qr in enumerate(qs) if qr.ask_ms > 0]
        answers: Dict[int, List[str]] = {}
        understood: Dict[int, List[str]] = {}
        interrupted: Dict[int, bool] = {}
        user_events: Dict[int, List[str]] = {}
        llm_text: Dict[int, List[str]] = {}
        greeting: List[str] = []
        for t, kind, text, flag in self._log:
            if kind == "transcript_assistant":
                owner = None
                for i, rt in replies:
                    if rt <= t:
                        owner = i
                if owner is None:
                    greeting.append(text)
                else:
                    answers.setdefault(owner, []).append(text)
                    interrupted[owner] = interrupted.get(owner, False) or flag
            elif kind in ("transcript_user", "user_transcript", "user_llm_text"):
                owner = None
                for i, at in asks:
                    if at <= t:
                        owner = i
                if owner is not None:
                    bucket = {"transcript_user": understood, "user_llm_text": llm_text}.get(kind, user_events)
                    bucket.setdefault(owner, []).append(text)
        self.result.greeting_text = " ".join(greeting)
        for t, stage, ms in self._stage_ms:
            owner = None
            for i, at in asks:
                if at <= t:
                    owner = i
            if owner is not None and getattr(qs[owner], f"server_{stage}_ms") is None:
                setattr(qs[owner], f"server_{stage}_ms", ms)     # the first sample is the question's own
        for i, qr in enumerate(qs):
            qr.answer_text = " ".join(answers.get(i, []))
            qr.understood_text = " ".join(understood.get(i) or llm_text.get(i) or user_events.get(i, []))
            qr.interrupted = interrupted.get(i, False)

    async def _converse(self) -> None:
        cfg, res = self.cfg, self.result
        started_at = time.monotonic()
        duration = cfg.call_duration_s
        if cfg.hang_up_on_time and duration:
            self._deadline_handle = asyncio.get_running_loop().call_later(duration, self._on_deadline)
        await self._await_greeting()
        silent_in_a_row = 0

        def out_of_time() -> bool:
            return duration is not None and time.monotonic() - started_at >= duration

        # one pass over the script, or (with a duration) as many passes as fit in the call
        for position in itertools.count():
            if duration is None and position >= len(self.questions):
                break
            q = self.questions[position % len(self.questions)]
            if self._stopping() or self._closed.is_set():
                break
            if out_of_time():
                self._duration_reached = True
                break
            if time.monotonic() - started_at > cfg.max_call_s:
                res.outcome, res.reason = TIME_LIMIT, f"max_call_s={cfg.max_call_s:.0f} reached"
                break
            await self._pause(cfg.think_time_s)
            if self._stopping() or self._closed.is_set():
                break
            if out_of_time():
                self._duration_reached = True
                break
            qr = await self._ask(position, q)
            res.questions.append(qr)
            if self._deadline_hit and qr.status != "call_ended":
                qr.status = "cut"      # in flight when we hung up on time: not the callee's failure, so not counted
                break
            res.questions_asked += 1
            if qr.status == "answered":
                res.questions_answered += 1
                silent_in_a_row = 0
            elif qr.status in ("no_answer", "unheard"):
                silent_in_a_row += 1
            if self.on_question is not None:
                self.on_question(qr)
            if qr.status == "stalled":
                # a connection that went silent in the middle of a turn is dead; asking more only holds its slot
                res.outcome = UNRESPONSIVE
                res.reason = f"the callee sent nothing for {cfg.answer_stall_s:.0f} s in the middle of an answer"
                break
            if qr.status in ("call_ended", "stopped"):
                break
            if cfg.abort_after_no_answers and silent_in_a_row >= cfg.abort_after_no_answers:
                res.outcome = UNRESPONSIVE
                res.reason = f"{silent_in_a_row} questions in a row got no answer"
                break

    # ------------------------------------------------------------------ run
    async def run(self) -> CallResult:
        res = self.result
        res.start_wall = time.time()
        try:
            if not await self._connect():
                return res
            if self.on_connected is not None:
                self.on_connected()
            if self._recording:
                self._rec = StereoRecorder(self.call_dir / "call.wav", self.bank.sr, self.record_cap_bytes)
            self._tasks = [asyncio.create_task(self._receive()), asyncio.create_task(self._pump())]
            await self._converse()
            if not res.outcome:
                self._classify_end()
        except asyncio.CancelledError:
            res.outcome, res.reason = res.outcome or STOPPED, res.reason or "cancelled"
            raise
        except Exception as e:   # a bug or an unexpected failure must not take the worker down
            res.outcome, res.reason = ERROR, f"{type(e).__name__}: {e}"[:200]
        finally:
            await self._finish()
        return res

    def _classify_end(self) -> None:
        res, ws = self.result, self._ws
        if self._deadline_handle is not None:
            self._deadline_handle.cancel()
        if self.stop.is_set():
            res.outcome, res.reason = STOPPED, "stopped by the operator"
            return
        last_ok = bool(res.questions) and res.questions[-1].status in ("answered", "no_answer", "unheard")
        if self._duration_reached or (not self.cfg.call_duration_s and last_ok
                                      and res.questions_asked >= res.questions_planned):
            res.outcome = COMPLETED
            return
        code = getattr(ws, "close_code", None)
        res.close_code = code
        reason = getattr(ws, "close_reason", "") or ""
        if code == 1000:
            res.outcome, res.reason = HUNG_UP, reason or "the callee ended the call"
        else:
            res.outcome, res.reason = DROPPED, f"{code}: {reason}" if reason else f"close code {code}"

    async def _finish(self) -> None:
        res = self.result
        if self._ws is not None:
            if res.close_code is None:
                res.close_code = getattr(self._ws, "close_code", None)
            if not self._pipecat:
                try:
                    await self._ws.send(protocol.stop_msg(self.call_id))
                except Exception:
                    pass
            await self._hard_close()
        self._closed.set()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        if self._rec is not None:
            res.recording_bytes = self._rec.close()
            res.recording_truncated = self._rec.truncated
            res.recording = str(self._rec.path)
        res.end_wall = time.time()
        if res.questions:
            self._attach_texts()
        if self.call_dir is not None and res.connected_wall is not None:
            self._write_transcript()     # a call that never connected has nothing to keep

    def _write_transcript(self) -> None:
        res = self.result
        try:
            self.call_dir.mkdir(parents=True, exist_ok=True)
            doc = res.to_dict()
            doc["events"] = [[round(t, 1), kind] for t, kind, _t, _f in self._log if kind != "audio_burst"]
            (self.call_dir / "transcript.json").write_text(
                json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
