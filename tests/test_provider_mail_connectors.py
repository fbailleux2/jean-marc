"""Tests for provider-aware Gmail and Outlook connectors."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import jean_marc.aggregator.api as agg_module
from jean_marc.aggregator.api import app
from jean_marc.aggregator.store import InMemoryStore


def setup_function() -> None:
    agg_module._store = InMemoryStore()
    agg_module._patterns = []


def test_gmail_and_outlook_connectors_normalize_provider_messages():
    with TestClient(app) as client:
        t0 = datetime.now(timezone.utc)

        gmail = client.post(
            "/connectors/gmail/messages",
            json={
                "session_id": "sess-mail",
                "process_context": "customer-quote",
                "timestamp": t0.isoformat(),
                "mailbox": "sales@example.com",
                "message_id": "gmail-001",
                "thread_id": "thread-001",
                "subject": "Customer quote request",
                "labels": ["INBOX", "CATEGORY_PERSONAL"],
                "snippet": "Please confirm availability",
                "reference_id": "Q-101",
            },
        )
        assert gmail.status_code == 201
        assert gmail.json()["payload"]["provider"] == "gmail"
        assert gmail.json()["payload"]["action"] == "email_received"

        outlook = client.post(
            "/connectors/outlook/messages",
            json={
                "session_id": "sess-mail",
                "process_context": "customer-quote",
                "timestamp": (t0 + timedelta(minutes=2)).isoformat(),
                "mailbox": "sales@example.com",
                "internet_message_id": "<outlook-001@example.com>",
                "conversation_id": "conv-001",
                "subject": "Re: Customer quote request",
                "folder": "Sent Items",
                "categories": ["Follow-up"],
                "reference_id": "Q-101",
            },
        )
        assert outlook.status_code == 201
        assert outlook.json()["payload"]["provider"] == "outlook"
        assert outlook.json()["payload"]["action"] == "email_sent"

        analysis = client.get("/analysis/customer-quote")
        assert analysis.status_code == 200
        body = analysis.json()

        labels = {step["label"] for step in body["observed_steps"]}
        assert "Review inbound email" in labels
        assert "Send outbound email" in labels

        input_artifacts = {artifact["name"] for artifact in body["input_artifacts"]}
        output_artifacts = {artifact["name"] for artifact in body["output_artifacts"]}
        assert "Connector email" in input_artifacts
        assert "Connector email" in output_artifacts

        recommendation_titles = {item["title"] for item in body["recommendations"]}
        assert "Register a declared baseline" in recommendation_titles
        assert "Automate cross-tool data flow" in recommendation_titles
