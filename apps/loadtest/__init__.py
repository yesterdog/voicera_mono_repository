"""Voicera load test: a master starts N slave callers against one callee over WSS.

Each caller speaks the same question script to ``/simulator/agent/{org}/{agent}`` using
cached text-to-speech, and keeps the callee's answers, transcript and a recording. See
``README.md``. The package only imports the low-level modules of ``apps.simulator``.
"""
from .caller import CallResult, LoadCaller, QuestionResult
from .config import ConfigError, LoadTestConfig, load_config_file
from .master import RunSummary, run_load_test
from .script import Question, ScriptError, load_script
from .speech import SpeechBank

__all__ = [
    "CallResult", "ConfigError", "LoadCaller", "LoadTestConfig", "Question", "QuestionResult",
    "RunSummary", "ScriptError", "SpeechBank", "load_config_file", "load_script", "run_load_test",
]
