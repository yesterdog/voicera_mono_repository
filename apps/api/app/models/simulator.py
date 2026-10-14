"""Request and response models for the simulator API."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from apps.simulator.channel import MAX_CALL_S, MIN_CALL_S


class SimulatorRunCreate(BaseModel):
    """Start a call from a ``plan`` (see ``apps/simulator/plan.py``), or from an old scenario."""

    agent_id: str = Field(min_length=1)
    plan: Optional[dict[str, Any]] = None
    preset: Optional[str] = Field(None, min_length=1)
    language: Optional[str] = Field(None, min_length=1)
    # Assisted calls only: how long the call may last (it can be extended while it runs).
    max_duration_s: Optional[StrictInt] = Field(None, ge=MIN_CALL_S, le=MAX_CALL_S)


class SimulatorRunSummary(BaseModel):
    """One row of the run list (no timeline, transcript or waveform)."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    agent_id: str
    agent_name: str
    created_by: str
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    status: str
    preset_id: str
    preset_label: str
    kind: str
    language: str
    verdict_status: Optional[str] = None
    failure_reason: Optional[str] = None
    error: Optional[str] = None
    stop_latency_ms: Optional[float] = None
    signal_latency_ms: Optional[float] = None
    duration_ms: Optional[float] = None
    max_duration_s: Optional[int] = None
    tests: list[str] = Field(default_factory=list)
    can_manage: bool = False


class SimulatorRunDetail(SimulatorRunSummary):
    provider: Optional[str] = None
    codec: Optional[str] = None
    sample_rate: Optional[int] = None
    verdict: Optional[dict[str, Any]] = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    events: list[dict[str, Any]] = Field(default_factory=list)
    transcripts: list[dict[str, Any]] = Field(default_factory=list)
    waveform: Optional[dict[str, Any]] = None
    caller: Optional[dict[str, Any]] = None
    audio_tracks: list[str] = Field(default_factory=list)
    injections: list[dict[str, Any]] = Field(default_factory=list)
    results: list[dict[str, Any]] = Field(default_factory=list)
    plan: Optional[dict[str, Any]] = None
    ended_reason: Optional[str] = None


class SimulatorRunList(BaseModel):
    runs: list[SimulatorRunSummary]
    total: int
    limit: int
    offset: int


class SimulatorCreator(BaseModel):
    email: str
    count: int


class SimulatorCreators(BaseModel):
    creators: list[SimulatorCreator]


class SimulatorPresets(BaseModel):
    presets: list[dict[str, Any]]


class SimulatorCommand(BaseModel):
    """What a person asks the simulated caller to do during a steered call."""

    type: str
    text: Optional[str] = None
    seconds: Optional[StrictInt] = None
    on: Optional[bool] = None
    after_ms: Optional[StrictInt] = None
    questions: Optional[list[StrictStr]] = None


class SimulatorLive(BaseModel):
    status: str
    events: list[dict[str, Any]]
    next: int
