"""Tests for Jean-Marc validator enrichment workflow."""

from __future__ import annotations

from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from jean_marc.models import FieldObservation, ProcedureState
from jean_marc.validator.api import app, set_pipeline
from jean_marc.validator.store import InMemoryObservationStore
from jean_marc.validator import api as validator_api


client = TestClient(app)


def setup_function() -> None:
    validator_api._store = InMemoryObservationStore()
    mock_pipeline = AsyncMock()
    mock_pipeline.run = AsyncMock(return_value="corpus-entry-001")
    set_pipeline(mock_pipeline)


def _observation() -> FieldObservation:
    return FieldObservation(
        process_context="invoice-exception",
        declared_procedure="Open the request and submit in SAP.",
        observed_behavior="Operators first enrich the spreadsheet then submit in SAP.",
        gap_score=0.82,
        supporting_patterns=["pattern-001"],
        state=ProcedureState.OBSERVED,
    )


def test_enrich_observation_updates_structured_fields():
    observation = _observation()
    register = client.post(
        "/observations/register",
        content=observation.model_dump_json(),
        headers={"Content-Type": "application/json"},
    )
    assert register.status_code == 201

    enrich = client.post(
        f"/observations/{observation.id}/enrich",
        json={
            "examples": ["Client email -> Excel -> SAP"],
            "business_rules": [
                {"condition": "VIP customer", "outcome": "Prioritize the case", "source": "analyst"}
            ],
            "recommendations": [
                {
                    "title": "Automate ERP hand-off",
                    "description": "Remove the manual spreadsheet bridge.",
                    "automation_potential": 0.9,
                }
            ],
            "metadata": {"analyst_note": "Validated with ops lead", "extra": {"reviewed": True}},
        },
    )
    assert enrich.status_code == 200
    body = enrich.json()
    assert body["examples"] == ["Client email -> Excel -> SAP"]
    assert body["business_rules"][0]["condition"] == "VIP customer"
    assert body["recommendations"][0]["title"] == "Automate ERP hand-off"
    assert body["metadata"]["analyst_note"] == "Validated with ops lead"
    assert body["metadata"]["extra"]["reviewed"] is True
