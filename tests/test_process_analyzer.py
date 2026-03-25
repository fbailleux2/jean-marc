"""Tests for Jean-Marc process reconstruction and gap analysis."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from jean_marc.aggregator.process_analyzer import ProcessAnalyzer
from jean_marc.models import (
    ArtifactDirection,
    ArtifactIO,
    ArtifactKind,
    BusinessEvent,
    BusinessRule,
    EventType,
    ProcedureDefinition,
    ProcedureStep,
    SessionTrace,
)


def _event(
    *,
    event_type: EventType,
    app: str,
    at: datetime,
    payload: dict | None = None,
) -> BusinessEvent:
    return BusinessEvent(
        type=event_type,
        app=app,
        timestamp=at,
        process_context="invoice-exception",
        session_id="sess-001",
        workstation_id="ws-001",
        payload=payload or {},
    )


def test_process_analyzer_reconstructs_steps_decisions_and_irritants():
    analyzer = ProcessAnalyzer()
    t0 = datetime.now(timezone.utc)
    trace = SessionTrace(
        session_id="sess-001",
        workstation_id="ws-001",
        process_context="invoice-exception",
        started_at=t0,
        ended_at=t0 + timedelta(minutes=6),
        events=[
            _event(event_type=EventType.APP_FOCUS, app="Outlook", at=t0),
            _event(event_type=EventType.APP_FOCUS, app="Excel", at=t0 + timedelta(seconds=20)),
            _event(event_type=EventType.SAVE, app="Excel", at=t0 + timedelta(seconds=45)),
            _event(
                event_type=EventType.ERP_EVENT,
                app="erp-connector",
                at=t0 + timedelta(seconds=90),
                payload={"invoice_id": "INV-42", "status": "EXCEPTION", "amount": 1400.0},
            ),
            _event(
                event_type=EventType.ANNOTATION,
                app="FlowFabric-Inbox",
                at=t0 + timedelta(seconds=100),
                payload={"text": "Si le client est VIP, je passe devant."},
            ),
            _event(event_type=EventType.APP_FOCUS, app="Outlook", at=t0 + timedelta(seconds=120)),
            _event(event_type=EventType.SUBMIT, app="SAP", at=t0 + timedelta(seconds=150)),
        ],
    )
    procedure = ProcedureDefinition(
        process_context="invoice-exception",
        name="Invoice exception handling",
        declared_procedure="Open the request, qualify the exception, submit the ERP correction.",
        steps=[
            ProcedureStep(position=1, label="Open Outlook"),
            ProcedureStep(position=2, label="Save data in Excel"),
            ProcedureStep(position=3, label="Submit in SAP"),
        ],
        input_artifacts=[
            ArtifactIO(
                name="Client email",
                kind=ArtifactKind.EMAIL,
                direction=ArtifactDirection.INPUT,
            )
        ],
        decision_rules=[
            BusinessRule(condition="VIP customer", outcome="Prioritize handling", source="declared"),
        ],
    )

    analysis = analyzer.analyze([trace], [], procedure)

    assert analysis.process_context == "invoice-exception"
    assert analysis.observed_steps
    assert any(step.label == "Save data in Excel" for step in analysis.observed_steps)
    assert any(decision.step_label == "Operator judgement" for decision in analysis.decisions)
    assert any(artifact.name == "Client email" for artifact in analysis.input_artifacts)
    assert any(
        irritant.kind.value in {"context_switch", "manual_transcription"}
        for irritant in analysis.irritants
    )
    assert analysis.divergence_score > 0
    assert "Jean-Marc reconstructed the live workflow" in analysis.summary
