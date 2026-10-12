"""Speaking one line that mixes languages: each run in its own voice, joined in order."""
import asyncio

import pytest

from apps.simulator.caller_speech import SpeechSynthesisError
from apps.simulator.mixed_speech import speak_mixed
from apps.simulator.tests.helpers import run


class Synth:
    """Returns PCM whose length identifies the call, so order can be checked."""

    def __init__(self, barrier=0, fail_on=None):
        self.calls, self.barrier, self.fail_on, self._waiting = [], barrier, fail_on, 0

    async def __call__(self, text, language, sample_rate):
        index = len(self.calls)
        self.calls.append((text, language, sample_rate))
        if self.fail_on == language:
            raise SpeechSynthesisError(f"no voice for {language}")
        if self.barrier:
            self._waiting += 1
            while self._waiting < self.barrier:       # every segment must be in flight at once
                await asyncio.sleep(0.005)
        return bytes([index + 1]) * (2 * (index + 1))


def test_a_single_language_line_is_one_synthesis_call():
    synth = Synth()
    pcm, segments = run(speak_mixed(synth, "मुझे किस्त बताइए", "hi", 8000))
    assert synth.calls == [("मुझे किस्त बताइए", "hi", 8000)]
    assert segments == [{"language": "hi", "text": "मुझे किस्त बताइए"}]
    assert pcm == b"\x01\x01"


def test_a_mixed_line_is_spoken_run_by_run_and_joined_in_text_order():
    synth = Synth()
    pcm, segments = run(speak_mixed(synth, "मुझे अपनी EMI की due date बताइए", "hi", 8000))
    assert [(t, l) for t, l, _ in synth.calls] == [
        ("मुझे अपनी", "hi"), ("EMI", "en"), ("की", "hi"), ("due date", "en"), ("बताइए", "hi")]
    assert [s["language"] for s in segments] == ["hi", "en", "hi", "en", "hi"]
    expected = b"".join(bytes([i + 1]) * (2 * (i + 1)) for i in range(5))
    assert pcm == expected


def test_the_runs_are_synthesised_at_the_same_time_not_one_after_another():
    synth = Synth(barrier=3)
    run(asyncio.wait_for(speak_mixed(synth, "मुझे EMI बताइए", "hi", 8000), 2))   # would hang if sequential


def test_if_any_run_cannot_be_spoken_nothing_is_returned():
    with pytest.raises(SpeechSynthesisError, match="no voice for en"):
        run(speak_mixed(Synth(fail_on="en"), "मुझे EMI बताइए", "hi", 8000))


def test_a_line_with_nothing_to_say_is_refused():
    with pytest.raises(SpeechSynthesisError, match="nothing"):
        run(speak_mixed(Synth(), "   ", "hi", 8000))
