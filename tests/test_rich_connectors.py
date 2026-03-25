"""Tests for rich connector events flowing into Jean-Marc analysis."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import jean_marc.aggregator.api as agg_module
from jean_marc.aggregator.api import app
from jean_marc.aggregator.store import InMemoryStore


def setup_function() -> None:
    agg_module._store = InMemoryStore()
    agg_module._patterns = []


def test_email_document_lookup_and_approval_connectors_feed_structured_analysis():
    t0 = datetime.now(timezone.utc)
    with TestClient(app) as client:
        requests = [
            (
                "/connectors/email/events",
                {
                    "session_id": "sess-rich",
                    "process_context": "quote-processing",
                    "timestamp": t0.isoformat(),
                    "direction": "inbound",
                    "subject": "Quote request",
                    "thread_id": "thread-77",
                    "reference_id": "Q-77",
                },
            ),
            (
                "/connectors/documents/events",
                {
                    "session_id": "sess-rich",
                    "process_context": "quote-processing",
                    "timestamp": (t0 + timedelta(seconds=30)).isoformat(),
                    "action": "open",
                    "document_kind": "quote_pdf",
                    "format": "pdf",
                    "document_id": "doc-77",
                    "reference_id": "Q-77",
                },
            ),
            (
                "/connectors/lookups/events",
                {
                    "session_id": "sess-rich",
                    "process_context": "quote-processing",
                    "timestamp": (t0 + timedelta(seconds=60)).isoformat(),
                    "system": "CRM",
                    "query": "Q-77",
                    "reference_id": "Q-77",
                },
            ),
            (
                "/connectors/approvals/events",
                {
                    "session_id": "sess-rich",
                    "process_context": "quote-processing",
                    "timestamp": (t0 + timedelta(seconds=90)).isoformat(),
                    "status": "requested",
                    "approver": "sales-manager",
                    "reference_id": "Q-77",
                },
            ),
            (
                "/connectors/approvals/events",
                {
                    "session_id": "sess-rich",
                    "process_context": "quote-processing",
                    "timestamp": (t0 + timedelta(minutes=8)).isoformat(),
                    "status": "received",
                    "approver": "sales-manager",
                    "reference_id": "Q-77",
                },
            ),
            (
                "/connectors/documents/events",
                {
                    "session_id": "sess-rich",
                    "process_context": "quote-processing",
                    "timestamp": (t0 + timedelta(minutes=9)).isoformat(),
                    "action": "export",
                    "document_kind": "quote_pdf",
                    "format": "pdf",
                    "document_id": "doc-77",
                    "reference_id": "Q-77",
                },
            ),
        ]

        for endpoint, payload in requests:
            response = client.post(endpoint, json=payload)
            assert response.status_code == 201
            assert response.json()["accepted"] == 1

        analysis = client.get("/analysis/quote-processing")
        assert analysis.status_code == 200
        body = analysis.json()

        labels = {step["label"] for step in body["observed_steps"]}
        assert "Review inbound email" in labels
        assert "Search in CRM" in labels
        assert "Request approval" in labels

        input_artifacts = {artifact["name"] for artifact in body["input_artifacts"]}
        output_artifacts = {artifact["name"] for artifact in body["output_artifacts"]}
        assert "Connector email" in input_artifacts
        assert "Quote Pdf" in input_artifacts
        assert "Quote Pdf" in output_artifacts

        irritant_kinds = {irritant["kind"] for irritant in body["irritants"]}
        assert "search" in irritant_kinds
        assert "double_entry" in irritant_kinds
        assert "validation_bottleneck" in irritant_kinds

        recommendation_titles = {item["title"] for item in body["recommendations"]}
        assert "Automate cross-tool data flow" in recommendation_titles
        assert "Shorten approval latency" in recommendation_titles
