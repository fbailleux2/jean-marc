"""Tests for Jean-Marc analysis exports and privacy/retention endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import jean_marc.aggregator.api as agg_module
from jean_marc.aggregator.api import app
from jean_marc.aggregator.store import InMemoryStore


def setup_function() -> None:
    agg_module._store = InMemoryStore()
    agg_module._patterns = []


def test_analysis_export_endpoints_expose_mermaid_report_and_recommendations():
    t0 = datetime.now(timezone.utc)
    with TestClient(app) as client:
        for payload in (
            {
                "session_id": "sess-export",
                "process_context": "quote-processing",
                "timestamp": t0.isoformat(),
                "direction": "inbound",
                "subject": "Quote request",
                "reference_id": "Q-77",
            },
            {
                "session_id": "sess-export",
                "process_context": "quote-processing",
                "timestamp": (t0 + timedelta(minutes=1)).isoformat(),
                "system": "CRM",
                "query": "Q-77",
                "reference_id": "Q-77",
            },
            {
                "session_id": "sess-export",
                "process_context": "quote-processing",
                "timestamp": (t0 + timedelta(minutes=7)).isoformat(),
                "status": "requested",
                "reference_id": "Q-77",
            },
            {
                "session_id": "sess-export",
                "process_context": "quote-processing",
                "timestamp": (t0 + timedelta(minutes=14)).isoformat(),
                "status": "received",
                "reference_id": "Q-77",
            },
        ):
            endpoint = "/connectors/email/events"
            if "system" in payload:
                endpoint = "/connectors/lookups/events"
            elif "status" in payload:
                endpoint = "/connectors/approvals/events"
            response = client.post(endpoint, json=payload)
            assert response.status_code == 201

        analysis = client.get("/analysis/quote-processing")
        assert analysis.status_code == 200
        assert analysis.json()["process_map_mermaid"].startswith("flowchart TD")

        mermaid = client.get("/analysis/quote-processing/mermaid")
        assert mermaid.status_code == 200
        assert "flowchart TD" in mermaid.text

        report = client.get("/analysis/quote-processing/report")
        assert report.status_code == 200
        assert "## Recommendations" in report.text
        assert "Shorten approval latency" in report.text

        recommendations = client.get("/analysis/quote-processing/recommendations")
        assert recommendations.status_code == 200
        assert any(
            item["title"] == "Shorten approval latency"
            for item in recommendations.json()
        )


def test_privacy_export_and_erase_rebuild_analysis():
    with TestClient(app) as client:
        procedure = {
            "process_context": "invoice-exception",
            "name": "Invoice exception handling",
            "declared_procedure": "Open the request and submit the correction.",
            "steps": [{"position": 1, "label": "Submit in SAP"}],
        }
        register = client.post("/procedures/register", json=procedure)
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
                    "session_id": "sess-private",
                    "workstation_id": "ws-private",
                    "payload": {},
                },
                {
                    "type": "submit",
                    "app": "SAP",
                    "timestamp": (t0 + timedelta(minutes=1)).isoformat(),
                    "process_context": "invoice-exception",
                    "session_id": "sess-private",
                    "workstation_id": "ws-private",
                    "payload": {},
                },
            ],
        )
        assert ingest.status_code == 202

        exported = client.get("/privacy/workstations/ws-private/export")
        assert exported.status_code == 200
        assert exported.json()["event_count"] == 2
        assert exported.json()["trace_count"] == 1

        erased = client.delete("/privacy/workstations/ws-private")
        assert erased.status_code == 200
        assert erased.json()["deleted_events"] == 2
        assert erased.json()["deleted_traces"] == 1
        assert erased.json()["analyses_updated"] >= 1

        reexported = client.get("/privacy/workstations/ws-private/export")
        assert reexported.status_code == 200
        assert reexported.json()["event_count"] == 0

        analysis = client.get("/analysis/invoice-exception")
        assert analysis.status_code == 200
        assert analysis.json()["summary"] == "No traces available yet for this process."


def test_retention_purge_trims_events_inside_remaining_trace():
    with TestClient(app) as client:
        t0 = datetime.now(timezone.utc)
        ingest = client.post(
            "/ingest",
            json=[
                {
                    "type": "app_focus",
                    "app": "Outlook",
                    "timestamp": t0.isoformat(),
                    "process_context": "invoice-exception",
                    "session_id": "sess-retention",
                    "workstation_id": "ws-retention",
                    "payload": {},
                },
                {
                    "type": "submit",
                    "app": "SAP",
                    "timestamp": (t0 + timedelta(minutes=10)).isoformat(),
                    "process_context": "invoice-exception",
                    "session_id": "sess-retention",
                    "workstation_id": "ws-retention",
                    "payload": {},
                },
            ],
        )
        assert ingest.status_code == 202

        purge = client.post(
            "/retention/purge",
            json={"before": (t0 + timedelta(minutes=5)).isoformat()},
        )
        assert purge.status_code == 200
        assert purge.json()["deleted_events"] == 1
        assert purge.json()["deleted_traces"] == 0
        assert purge.json()["analyses_updated"] >= 1

        exported = client.get("/privacy/workstations/ws-retention/export")
        assert exported.status_code == 200
        body = exported.json()
        assert body["event_count"] == 1
        assert body["trace_count"] == 1
        assert len(body["traces"][0]["events"]) == 1
