"""Waiting for the agent: what it does after the caller speaks, and when it has finished."""
import asyncio

from .session import Session

TRANSCRIPT_GRACE_S = 0.8   # a turn's text is reported just after the turn ends


def agent_stopped(s: Session) -> bool:
    return bool(s.events.find("bot_stopped_speaking", source="bot")) and s.bot_speech_ms() == 0


def agent_utterance_ms(s: Session) -> float:
    started = s.events.find("bot_started_speaking", source="bot")
    stopped = s.events.find("bot_stopped_speaking", source="bot")
    if not started or not stopped:
        return 0.0
    return max(0.0, stopped[-1].t_ms - started[-1].t_ms)


async def await_reaction(s: Session, fire: float, timeout_s: float):
    """The agent's own signal that it was interrupted (clearAudio or an interruption event)."""
    def reaction():
        return (s.events.first("interruption", after_ms=fire, source="bot")
                or s.events.first("clear_received", after_ms=fire, source="bot"))
    try:
        return await s.wait_for(reaction, timeout=timeout_s)
    except (TimeoutError, ConnectionError):
        return reaction()


async def await_reply(s: Session, after_ms: float, timeout_s: float):
    try:
        return await s.wait_for(lambda: s.events.first("bot_started_speaking", after_ms=after_ms + 1,
                                                       source="bot"), timeout=timeout_s)
    except (TimeoutError, ConnectionError):
        return None


async def await_reply_end(s: Session, reply_started_ms: float, timeout_s: float) -> None:
    """Let the reply finish so its transcript (reported when the turn ends) is captured.

    Bounded: a very long reply is cut off at ``timeout_s`` and simply has no transcript.
    """
    try:
        await s.wait_for(lambda: s.events.first("bot_stopped_speaking", after_ms=reply_started_ms + 1,
                                                source="bot"), timeout=timeout_s)
        await asyncio.sleep(TRANSCRIPT_GRACE_S)
    except (TimeoutError, ConnectionError):
        pass


async def await_playout_end(s: Session, timeout_s: float) -> None:
    """Let the agent's speech finish *playing*, not just finish being generated.

    Text-to-speech is generated much faster than it is spoken, so the agent reports that it has
    stopped long before the caller has heard the end. Hanging up then would cut the end of the
    reply out of the recording and the live stream. Bounded by ``timeout_s``.
    """
    def finished() -> bool:
        end = s.playout.last_audible_end_ms()
        return end is None or s.now_ms() >= end
    try:
        await s.wait_for(finished, timeout=timeout_s)
    except (TimeoutError, ConnectionError):
        pass
