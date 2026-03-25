"""Core data models for Jean-Marc.

These models cover both the raw observation pipeline and the machine-readable
process intelligence produced from it:

BusinessEvent → SessionTrace → PatternHypothesis → ProcessAnalysis → FieldObservation
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


class EventType(StrEnum):
    """Structural action types captured from the workstation or source systems."""

    APP_FOCUS = "app_focus"
    APP_BLUR = "app_blur"
    SAVE = "save"
    SUBMIT = "submit"
    EXPORT = "export"
    PRINT = "print"
    ANNOTATION = "annotation"
    ERP_EVENT = "erp_event"
    CUSTOM = "custom"


class ProcedureState(StrEnum):
    """Lifecycle states for a documented or observed procedure."""

    DECLARED = "declared"
    OBSERVED = "observed"
    VALIDATED = "validated"
    RECOMMENDED = "recommended"
    AUTOMATABLE = "automatable"
    FORBIDDEN = "forbidden"
    TOLERATED_LOCAL_VARIANT = "tolerated_local_variant"


class ArtifactDirection(StrEnum):
    INPUT = "input"
    OUTPUT = "output"


class ArtifactKind(StrEnum):
    GENERIC = "generic"
    EMAIL = "email"
    CALL = "call"
    FILE = "file"
    PDF = "pdf"
    FORM = "form"
    ERP_RECORD = "erp_record"
    MESSAGE = "message"
    PAPER = "paper"


class IrritantKind(StrEnum):
    DOUBLE_ENTRY = "double_entry"
    CONTEXT_SWITCH = "context_switch"
    REWORK = "rework"
    SEARCH = "search"
    WAITING = "waiting"
    VALIDATION_BOTTLENECK = "validation_bottleneck"
    MANUAL_TRANSCRIPTION = "manual_transcription"
    UNKNOWN = "unknown"


class BusinessEvent(BaseModel):
    """A single discrete event captured in a business context."""

    id: str = Field(default_factory=_uuid)
    type: EventType
    app: str = Field(description="Application name or identifier")
    timestamp: datetime = Field(default_factory=_now)
    process_context: str = Field(
        description="Business process this event belongs to (e.g. 'invoice-exception')"
    )
    session_id: str = Field(description="Identifier of the originating session trace")
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="Event-specific data, filtered for PII before central storage",
    )
    workstation_id: str = Field(
        description="Pseudonymous workstation identifier (never a username)"
    )
    schema_version: str = Field(default="2.0")

    model_config = {"frozen": True}


class SessionTrace(BaseModel):
    """A time-bounded sequence of BusinessEvents for one operator session."""

    session_id: str = Field(default_factory=_uuid)
    workstation_id: str
    process_context: str
    started_at: datetime = Field(default_factory=_now)
    ended_at: datetime | None = None
    events: list[BusinessEvent] = Field(default_factory=list)
    schema_version: str = Field(default="2.0")

    @field_validator("ended_at")
    @classmethod
    def ended_after_started(cls, v: datetime | None, info: Any) -> datetime | None:
        if v is not None and "started_at" in info.data and v < info.data["started_at"]:
            raise ValueError("ended_at must be after started_at")
        return v

    @property
    def duration_seconds(self) -> float | None:
        if self.ended_at is None:
            return None
        return (self.ended_at - self.started_at).total_seconds()


class PatternHypothesis(BaseModel):
    """A recurring event sequence detected across multiple traces."""

    id: str = Field(default_factory=_uuid)
    pattern: list[EventType] = Field(description="Ordered sequence of event types")
    frequency: int = Field(ge=1, description="Number of traces containing this pattern")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence score [0, 1]")
    source_trace_ids: list[str] = Field(
        description="Session trace IDs this pattern was extracted from"
    )
    process_context: str
    first_seen: datetime = Field(default_factory=_now)
    last_seen: datetime = Field(default_factory=_now)
    state: ProcedureState = Field(default=ProcedureState.OBSERVED)
    schema_version: str = Field(default="2.0")

    @field_validator("source_trace_ids")
    @classmethod
    def at_least_one_source(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("source_trace_ids must contain at least one trace ID")
        return v


class ArtifactIO(BaseModel):
    """A materialized input or output artifact in a process."""

    id: str = Field(default_factory=_uuid)
    name: str
    kind: ArtifactKind = Field(default=ArtifactKind.GENERIC)
    direction: ArtifactDirection
    source: str = Field(default="")
    description: str = Field(default="")
    examples: list[str] = Field(default_factory=list)


class BusinessRule(BaseModel):
    """An explicit or inferred business rule."""

    id: str = Field(default_factory=_uuid)
    condition: str
    outcome: str
    rationale: str = Field(default="")
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source: str = Field(default="")
    examples: list[str] = Field(default_factory=list)


class DecisionPoint(BaseModel):
    """A point where operators choose between multiple next actions."""

    id: str = Field(default_factory=_uuid)
    step_label: str
    question: str
    rules: list[BusinessRule] = Field(default_factory=list)
    signals: list[str] = Field(default_factory=list)
    frequency: int = Field(default=1, ge=1)


class Irritant(BaseModel):
    """A recurring source of friction in the real process."""

    id: str = Field(default_factory=_uuid)
    kind: IrritantKind = Field(default=IrritantKind.UNKNOWN)
    title: str
    description: str
    frequency: int = Field(default=1, ge=1)
    severity: float = Field(default=0.5, ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    impacted_steps: list[str] = Field(default_factory=list)


class ProcessRecommendation(BaseModel):
    """A recommended next action to improve or automate part of the process."""

    id: str = Field(default_factory=_uuid)
    title: str
    description: str
    rationale: str = Field(default="")
    automation_potential: float = Field(default=0.5, ge=0.0, le=1.0)
    impacted_steps: list[str] = Field(default_factory=list)
    related_irritants: list[str] = Field(default_factory=list)


class ProcedureStep(BaseModel):
    """A declared or observed step in a process."""

    id: str = Field(default_factory=_uuid)
    position: int = Field(ge=1)
    label: str
    app: str = Field(default="")
    description: str = Field(default="")
    expected_event_types: list[EventType] = Field(default_factory=list)
    expected_inputs: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)


class ObservedStep(BaseModel):
    """An aggregated step reconstructed from traces."""

    id: str = Field(default_factory=_uuid)
    position: int = Field(ge=1)
    label: str
    app: str = Field(default="")
    event_types: list[EventType] = Field(default_factory=list)
    frequency: int = Field(default=1, ge=1)
    average_duration_seconds: float | None = None
    source_trace_ids: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ProcedureDefinition(BaseModel):
    """The officially declared procedure used as comparison baseline."""

    id: str = Field(default_factory=_uuid)
    process_context: str
    name: str
    objective: str = Field(default="")
    owner: str = Field(default="")
    version: str = Field(default="1.0")
    declared_procedure: str = Field(default="")
    steps: list[ProcedureStep] = Field(default_factory=list)
    input_artifacts: list[ArtifactIO] = Field(default_factory=list)
    output_artifacts: list[ArtifactIO] = Field(default_factory=list)
    decision_rules: list[BusinessRule] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)
    schema_version: str = Field(default="2.0")


class ProcessAnalysis(BaseModel):
    """A machine-readable reconstruction of the real process."""

    id: str = Field(default_factory=_uuid)
    process_context: str
    procedure_id: str | None = None
    procedure_name: str | None = None
    declared_steps: list[ProcedureStep] = Field(default_factory=list)
    observed_steps: list[ObservedStep] = Field(default_factory=list)
    decisions: list[DecisionPoint] = Field(default_factory=list)
    irritants: list[Irritant] = Field(default_factory=list)
    input_artifacts: list[ArtifactIO] = Field(default_factory=list)
    output_artifacts: list[ArtifactIO] = Field(default_factory=list)
    business_rules: list[BusinessRule] = Field(default_factory=list)
    recommendations: list[ProcessRecommendation] = Field(default_factory=list)
    supporting_patterns: list[str] = Field(default_factory=list)
    coverage_score: float = Field(default=0.0, ge=0.0, le=1.0)
    divergence_score: float = Field(default=0.0, ge=0.0, le=1.0)
    summary: str = Field(default="")
    process_map_mermaid: str = Field(default="")
    generated_at: datetime = Field(default_factory=_now)
    schema_version: str = Field(default="2.0")


class FieldObservation(BaseModel):
    """A governed representation of the gap between declared and real work."""

    id: str = Field(default_factory=_uuid)
    process_context: str
    declared_procedure: str = Field(
        description="The official procedure as documented"
    )
    observed_behavior: str = Field(
        description="What actually happens in the field (human-readable summary)"
    )
    gap_score: float = Field(
        ge=0.0,
        le=1.0,
        description="Divergence score: 0 = no gap, 1 = completely different",
    )
    supporting_patterns: list[str] = Field(
        description="PatternHypothesis IDs that support this observation"
    )
    observed_steps: list[ObservedStep] = Field(default_factory=list)
    decisions: list[DecisionPoint] = Field(default_factory=list)
    irritants: list[Irritant] = Field(default_factory=list)
    input_artifacts: list[ArtifactIO] = Field(default_factory=list)
    output_artifacts: list[ArtifactIO] = Field(default_factory=list)
    business_rules: list[BusinessRule] = Field(default_factory=list)
    recommendations: list[ProcessRecommendation] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    state: ProcedureState = Field(default=ProcedureState.OBSERVED)
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Extensible metadata: rejection_reason, tags, corpus bundle, etc.",
    )
    created_at: datetime = Field(default_factory=_now)
    validated_at: datetime | None = None
    validated_by: str | None = None
    schema_version: str = Field(default="2.0")

    def is_validated(self) -> bool:
        return self.state == ProcedureState.VALIDATED and self.validated_at is not None
