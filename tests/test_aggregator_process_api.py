"""API tests for Jean-Marc declared procedures and reconstructed analyses."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient

import jean_marc.aggregator.api as agg_module
from jean_marc.aggregator.api import app
from jean_marc.aggregator.store import InMemoryStore


client = TestClient(app)


def setup_function() -> None:
    agg_module._store = InMemoryStore()
    agg_module._patterns = []


def test_register_procedure_then_get_analysis_after_ingest():
    procedure = {
        "process_context": "invoice-exception",
        "name": "Invoice exception handling",
        "declared_procedure": "Open the email, capture details, submit the correction in SAP.",
        "steps": [
            {"position": 1, "label": "Open Outlook"},
            {"position": 2, "label": "Save data in Excel"},
            {"position": 3, "label": "Submit in SAP"},
        ],
    }

    register = client.post("/procedures/register", json=procedure)
    assert register.status_code == 201
    assert register.json()["name"] == "Invoice exception handling"

    events = [
        {
            "type": "app_focus",
            "app": "Outlook",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "process_context": "invoice-exception",
            "session_id": "sess-a",
            "workstation_id": "ws-a",
            "payload": {},
        },
        {
            "type": "save",
            "app": "Excel",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "process_context": "invoice-exception",
            "session_id": "sess-a",
            "workstation_id": "ws-a",
            "payload": {},
        },
        {
            "type": "submit",
            "app": "SAP",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "process_context": "invoice-exception",
            "session_id": "sess-a",
            "workstation_id": "ws-a",
            "payload": {},
        },
    ]
    ingest = client.post("/ingest", json=events)
    assert ingest.status_code == 202
    assert ingest.json()["analyses_updated"] == 1

    analysis = client.get("/analysis/invoice-exception")
    assert analysis.status_code == 200
    body = analysis.json()
    assert body["procedure_name"] == "Invoice exception handling"
    assert len(body["observed_steps"]) >= 3
    assert "supporting_patterns" in body


def test_annotation_connector_ingests_note_into_pipeline():
    response = client.post(
        "/connectors/annotations",
        json={
            "session_id": "sess-note",
            "process_context": "invoice-exception",
            "text": "Si le client est presse, je passe devant.",
        },
    )
    assert response.status_code == 201
    assert response.json()["type"] == "annotation"
    assert response.json()["accepted"] == 1
