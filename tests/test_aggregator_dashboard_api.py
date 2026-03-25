"""Tests for analytics overview, BPMN export and aggregator dashboard UI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import jean_marc.aggregator.api as agg_module
from jean_marc.aggregator.api import app
from jean_marc.aggregator.store import InMemoryStore


def setup_function() -> None:
    agg_module._store = InMemoryStore()
    agg_module._patterns = []


def test_analytics_overview_process_list_bpmn_and_ui():
    with TestClient(app) as client:
        register = client.post(
            "/procedures/register",
            json={
                "process_context": "invoice-exception",
                "name": "Invoice exception handling",
                "declared_procedure": "Open the request, capture data, submit in SAP.",
                "steps": [
                    {"position": 1, "label": "Open Outlook"},
                    {"position": 2, "label": "Submit in SAP"},
                ],
            },
        )
        assert register.status_code == 201

        t0 = datetime.now(timezone.utc)
        ingest = client.post(
            "/ingest",
            json=[
                {
                    "type": "app_focus",
                    "app": "Outlook",
                    "timestamp": t0.isoformat(),
                    "process_context": "invoice-exception",
                    "session_id": "sess-dashboard",
                    "workstation_id": "ws-dashboard",
                    "payload": {},
                },
                {
                    "type": "submit",
                    "app": "SAP",
                    "timestamp": (t0 + timedelta(minutes=1)).isoformat(),
                    "process_context": "invoice-exception",
                    "session_id": "sess-dashboard",
                    "workstation_id": "ws-dashboard",
                    "payload": {},
                },
            ],
        )
        assert ingest.status_code == 202

        overview = client.get("/analytics/overview")
        assert overview.status_code == 200
        overview_body = overview.json()
        assert overview_body["process_count"] == 1
        assert overview_body["declared_process_count"] == 1
        assert overview_body["active_process_count"] == 1
        assert overview_body["trace_count"] == 1
        assert overview_body["event_count"] == 2

        processes = client.get("/analytics/processes")
        assert processes.status_code == 200
        process_body = processes.json()
        assert len(process_body) == 1
        assert process_body[0]["process_context"] == "invoice-exception"
        assert process_body[0]["trace_count"] == 1
        assert process_body[0]["event_count"] == 2

        bpmn = client.get("/analysis/invoice-exception/bpmn")
        assert bpmn.status_code == 200
        assert "<bpmn:definitions" in bpmn.text
        assert "<bpmn:task" in bpmn.text

        root = client.get("/", follow_redirects=False)
        assert root.status_code in {302, 307}
        assert root.headers["location"] == "/ui/"

        ui = client.get("/ui/")
        assert ui.status_code == 200
        assert "Process Intelligence Atlas" in ui.text
