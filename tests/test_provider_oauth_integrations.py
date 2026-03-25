"""Tests for real provider OAuth and webhook integrations."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import respx
from fastapi.testclient import TestClient

from jean_marc.aggregator.api import app


def _b64_json(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def test_gmail_oauth_callback_and_webhook_ingest(monkeypatch, tmp_path):
    monkeypatch.setenv("JEAN_PROVIDER_STORE_PATH", str(tmp_path / "providers.json"))
    monkeypatch.setenv("JEAN_CONNECTOR_STATE_SECRET", "state-secret")
    monkeypatch.setenv("JEAN_GMAIL_CLIENT_ID", "gmail-client")
    monkeypatch.setenv("JEAN_GMAIL_CLIENT_SECRET", "gmail-secret")
    monkeypatch.setenv("JEAN_GMAIL_PUBSUB_TOPIC", "projects/demo/topics/jean-marc")

    with TestClient(app) as client:
        start = client.get(
            "/connectors/providers/gmail/oauth/start",
            params={"process_context": "customer-quote", "workstation_id": "ws-gmail"},
            follow_redirects=False,
        )
        assert start.status_code in {302, 307}
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

        with respx.mock:
            respx.post("https://oauth2.googleapis.com/token").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "access_token": "gmail-access",
                        "refresh_token": "gmail-refresh",
                        "expires_in": 3600,
                        "scope": "https://www.googleapis.com/auth/gmail.readonly",
                    },
                )
            )
            respx.get("https://gmail.googleapis.com/gmail/v1/users/me/profile").mock(
                return_value=httpx.Response(
                    200,
                    json={"emailAddress": "sales@example.com", "historyId": "55"},
                )
            )
            respx.post("https://gmail.googleapis.com/gmail/v1/users/me/watch").mock(
                return_value=httpx.Response(
                    200,
                    json={"historyId": "56", "expiration": str(int((_future_ms())) )},
                )
            )

            callback = client.get(
                "/connectors/providers/gmail/oauth/callback",
                params={"code": "abc", "state": state},
            )
            assert callback.status_code == 200
            assert "Gmail integration connected" in callback.text

        connections = client.get("/connectors/providers/connections")
        assert connections.status_code == 200
        body = connections.json()
        assert len(body) == 1
        assert body[0]["provider"] == "gmail"
        assert body[0]["mailbox"] == "sales@example.com"

        with respx.mock:
            respx.get("https://gmail.googleapis.com/gmail/v1/users/me/history").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "history": [
                            {
                                "messagesAdded": [{"message": {"id": "msg-1"}}],
                            }
                        ],
                        "historyId": "57",
                    },
                )
            )
            respx.get("https://gmail.googleapis.com/gmail/v1/users/me/messages/msg-1").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "id": "msg-1",
                        "threadId": "thread-1",
                        "labelIds": ["INBOX"],
                        "internalDate": str(int(datetime.now(timezone.utc).timestamp() * 1000)),
                        "payload": {
                            "headers": [
                                {"name": "Subject", "value": "Customer quote request"},
                                {"name": "Message-ID", "value": "<msg-1@example.com>"},
                            ]
                        },
                    },
                )
            )

            webhook = client.post(
                "/connectors/providers/gmail/webhooks",
                json={
                    "message": {
                        "data": _b64_json({"emailAddress": "sales@example.com", "historyId": "57"})
                    }
                },
            )
            assert webhook.status_code == 200
            assert webhook.json()["events"] == 1

        analysis = client.get("/analysis/customer-quote")
        assert analysis.status_code == 200
        labels = {step["label"] for step in analysis.json()["observed_steps"]}
        assert "Review inbound email" in labels


def test_outlook_oauth_callback_notifications_and_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("JEAN_PROVIDER_STORE_PATH", str(tmp_path / "providers.json"))
    monkeypatch.setenv("JEAN_CONNECTOR_STATE_SECRET", "state-secret")
    monkeypatch.setenv("JEAN_OUTLOOK_CLIENT_ID", "outlook-client")
    monkeypatch.setenv("JEAN_OUTLOOK_CLIENT_SECRET", "outlook-secret")
    monkeypatch.setenv("JEAN_OUTLOOK_TENANT_ID", "common")

    with TestClient(app) as client:
        start = client.get(
            "/connectors/providers/outlook/oauth/start",
            params={"process_context": "customer-quote", "workstation_id": "ws-outlook"},
            follow_redirects=False,
        )
        assert start.status_code in {302, 307}
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

        with respx.mock:
            respx.post("https://login.microsoftonline.com/common/oauth2/v2.0/token").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "access_token": "outlook-access",
                        "refresh_token": "outlook-refresh",
                        "expires_in": 3600,
                        "scope": "offline_access openid profile https://graph.microsoft.com/Mail.Read",
                    },
                )
            )
            respx.get("https://graph.microsoft.com/v1.0/me").mock(
                return_value=httpx.Response(
                    200,
                    json={"mail": "sales@example.com", "id": "user-1"},
                )
            )
            respx.post("https://graph.microsoft.com/v1.0/subscriptions").mock(
                return_value=httpx.Response(
                    201,
                    json={
                        "id": "sub-1",
                        "expirationDateTime": "2026-03-27T10:00:00Z",
                    },
                )
            )

            callback = client.get(
                "/connectors/providers/outlook/callback",
                params={"code": "xyz", "state": state},
            )
            assert callback.status_code == 200
            assert "Outlook integration connected" in callback.text

        validate = client.post("/connectors/providers/outlook/notifications?validationToken=hello")
        assert validate.status_code == 200
        assert validate.text == "hello"

        connections = client.get("/connectors/providers/connections")
        connection = connections.json()[0]
        assert connection["provider"] == "outlook"

        store_payload = json.loads((tmp_path / "providers.json").read_text(encoding="utf-8"))
        stored = store_payload["connections"][0]

        with respx.mock:
            respx.get("https://graph.microsoft.com/v1.0/me/messages/message-1").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "id": "message-1",
                        "conversationId": "conv-1",
                        "subject": "Re: Customer quote request",
                        "receivedDateTime": "2026-03-25T09:15:00Z",
                        "internetMessageId": "<outlook-1@example.com>",
                        "from": {"emailAddress": {"address": "sales@example.com"}},
                        "toRecipients": [],
                    },
                )
            )

            notify = client.post(
                "/connectors/providers/outlook/notifications",
                json={
                    "value": [
                        {
                            "subscriptionId": stored["outlook_subscription_id"],
                            "clientState": stored["outlook_client_state"],
                            "resourceData": {"id": "message-1"},
                        }
                    ]
                },
            )
            assert notify.status_code == 200
            assert notify.json()["events"] == 1

        analysis = client.get("/analysis/customer-quote")
        assert analysis.status_code == 200
        labels = {step["label"] for step in analysis.json()["observed_steps"]}
        assert "Send outbound email" in labels


def _future_ms() -> float:
    return (datetime.now(timezone.utc) + timedelta(days=1)).timestamp() * 1000
