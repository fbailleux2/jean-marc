"""Real Gmail and Outlook OAuth + webhook integrations for Jean-Marc."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from jean_marc.auth import require_auth
from jean_marc.models import BusinessEvent, EventType

router = APIRouter(tags=["provider-connectors"])

log = structlog.get_logger()

_IngestHandler = Callable[[list[BusinessEvent]], Awaitable[dict]]


async def _default_ingest(events: list[BusinessEvent]) -> dict:
    return {"accepted": len(events), "events": [event.model_dump(mode="json") for event in events]}


_ingest_handler: _IngestHandler = _default_ingest


def set_ingest_handler(handler: _IngestHandler) -> None:
    global _ingest_handler
    _ingest_handler = handler


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _base64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _base64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


class ProviderConnection(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    provider: str
    mailbox: str
    process_context: str
    workstation_id: str
    session_hint: str = Field(default="")
    access_token: str = Field(default="")
    refresh_token: str = Field(default="")
    token_expires_at: datetime | None = None
    scopes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    gmail_history_id: str = Field(default="")
    gmail_watch_expiration: datetime | None = None
    outlook_subscription_id: str = Field(default="")
    outlook_subscription_expiration: datetime | None = None
    outlook_client_state: str = Field(default="")
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)


class ProviderConnectionSummary(BaseModel):
    id: str
    provider: str
    mailbox: str
    process_context: str
    workstation_id: str
    scopes: list[str] = Field(default_factory=list)
    gmail_history_id: str = Field(default="")
    gmail_watch_expiration: datetime | None = None
    outlook_subscription_id: str = Field(default="")
    outlook_subscription_expiration: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ProviderConnectionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def list(self) -> list[ProviderConnection]:
        raw = _json_file(self.path)
        return [ProviderConnection.model_validate(item) for item in raw.get("connections", [])]

    def save_all(self, items: list[ProviderConnection]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"connections": [item.model_dump(mode="json") for item in items]}
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def upsert(self, connection: ProviderConnection) -> ProviderConnection:
        items = self.list()
        replaced = False
        for index, item in enumerate(items):
            if item.id == connection.id:
                items[index] = connection
                replaced = True
                break
        if not replaced:
            items.append(connection)
        self.save_all(items)
        return connection

    def get(self, connection_id: str) -> ProviderConnection | None:
        for item in self.list():
            if item.id == connection_id:
                return item
        return None

    def find_by_mailbox(self, provider: str, mailbox: str) -> ProviderConnection | None:
        mailbox_key = mailbox.strip().lower()
        for item in self.list():
            if item.provider == provider and item.mailbox.strip().lower() == mailbox_key:
                return item
        return None

    def find_by_outlook_subscription(self, subscription_id: str) -> ProviderConnection | None:
        for item in self.list():
            if item.outlook_subscription_id == subscription_id:
                return item
        return None

    def delete(self, connection_id: str) -> None:
        items = [item for item in self.list() if item.id != connection_id]
        self.save_all(items)


class StateCodec:
    def __init__(self, secret: str) -> None:
        self.secret = secret.encode("utf-8")

    def dumps(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        signature = hmac.new(self.secret, raw, hashlib.sha256).digest()
        return f"{_base64url_encode(raw)}.{_base64url_encode(signature)}"

    def loads(self, token: str) -> dict[str, Any]:
        try:
            raw_part, sig_part = token.split(".", 1)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid OAuth state token") from exc

        raw = _base64url_decode(raw_part)
        signature = _base64url_decode(sig_part)
        expected = hmac.new(self.secret, raw, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise HTTPException(status_code=400, detail="OAuth state signature mismatch")
        return json.loads(raw)


def _state_codec() -> StateCodec:
    secret = (
        os.environ.get("JEAN_CONNECTOR_STATE_SECRET")
        or os.environ.get("JEAN_API_KEY")
        or os.environ.get("JEAN_GMAIL_CLIENT_SECRET")
        or os.environ.get("JEAN_OUTLOOK_CLIENT_SECRET")
    )
    if not secret:
        raise HTTPException(
            status_code=500,
            detail="Missing connector state secret. Set JEAN_CONNECTOR_STATE_SECRET or provider secrets.",
        )
    return StateCodec(secret)


def _connection_store() -> ProviderConnectionStore:
    path = Path(os.environ.get("JEAN_PROVIDER_STORE_PATH", "jean-marc-provider-connections.json"))
    return ProviderConnectionStore(path)


def _derive_url(request: Request, suffix: str, env_name: str | None = None) -> str:
    env_value = os.environ.get(env_name or "")
    if env_value:
        return env_value.rstrip("/")
    public_base = os.environ.get("JEAN_PUBLIC_BASE_URL", "").rstrip("/")
    if public_base:
        return f"{public_base}{suffix}"
    base = str(request.base_url).rstrip("/")
    return f"{base}{suffix}"


def _provider_session_id(connection: ProviderConnection, event_time: datetime) -> str:
    if connection.session_hint:
        return connection.session_hint
    return f"{connection.id}:{event_time.strftime('%Y%m%d')}"


def _extract_header(headers: list[dict[str, str]], name: str) -> str:
    wanted = name.lower()
    for item in headers:
        if item.get("name", "").lower() == wanted:
            return item.get("value", "")
    return ""


def _summary(connection: ProviderConnection) -> ProviderConnectionSummary:
    return ProviderConnectionSummary(
        id=connection.id,
        provider=connection.provider,
        mailbox=connection.mailbox,
        process_context=connection.process_context,
        workstation_id=connection.workstation_id,
        scopes=connection.scopes,
        gmail_history_id=connection.gmail_history_id,
        gmail_watch_expiration=connection.gmail_watch_expiration,
        outlook_subscription_id=connection.outlook_subscription_id,
        outlook_subscription_expiration=connection.outlook_subscription_expiration,
        created_at=connection.created_at,
        updated_at=connection.updated_at,
    )


class GmailOAuthClient:
    authorize_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"
    profile_url = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
    watch_url = "https://gmail.googleapis.com/gmail/v1/users/me/watch"
    history_url = "https://gmail.googleapis.com/gmail/v1/users/me/history"
    message_url_template = "https://gmail.googleapis.com/gmail/v1/users/me/messages/{message_id}"

    def __init__(self, request: Request) -> None:
        self.client_id = os.environ.get("JEAN_GMAIL_CLIENT_ID", "")
        self.client_secret = os.environ.get("JEAN_GMAIL_CLIENT_SECRET", "")
        self.redirect_uri = _derive_url(
            request,
            "/connectors/providers/gmail/callback",
            "JEAN_GMAIL_REDIRECT_URI",
        )
        self.scopes = os.environ.get(
            "JEAN_GMAIL_SCOPES",
            "https://www.googleapis.com/auth/gmail.readonly",
        ).split()
        self.pubsub_topic = os.environ.get("JEAN_GMAIL_PUBSUB_TOPIC", "")
        self.watch_label_ids = [
            value.strip()
            for value in os.environ.get("JEAN_GMAIL_WATCH_LABEL_IDS", "").split(",")
            if value.strip()
        ]
        self.watch_label_filter_behavior = os.environ.get(
            "JEAN_GMAIL_WATCH_LABEL_FILTER_BEHAVIOR",
            "",
        ).strip()

    def validate(self) -> None:
        if not self.client_id or not self.client_secret:
            raise HTTPException(status_code=500, detail="Missing Gmail OAuth client credentials")
        if not self.pubsub_topic:
            raise HTTPException(status_code=500, detail="Missing JEAN_GMAIL_PUBSUB_TOPIC")

    def authorization_redirect(self, state: str) -> str:
        self.validate()
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": " ".join(self.scopes),
                "access_type": "offline",
                "include_granted_scopes": "true",
                "prompt": "consent",
                "state": state,
            }
        )
        return f"{self.authorize_url}?{query}"

    async def exchange_code(self, code: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                self.token_url,
                data={
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": self.redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        response.raise_for_status()
        return response.json()

    async def refresh_access_token(self, refresh_token: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                self.token_url,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        response.raise_for_status()
        return response.json()

    async def get_profile(self, access_token: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                self.profile_url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        response.raise_for_status()
        return response.json()

    async def start_watch(self, access_token: str) -> dict[str, Any]:
        self.validate()
        payload: dict[str, Any] = {"topicName": self.pubsub_topic}
        if self.watch_label_ids:
            payload["labelIds"] = self.watch_label_ids
        if self.watch_label_filter_behavior:
            payload["labelFilterBehavior"] = self.watch_label_filter_behavior
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                self.watch_url,
                headers={"Authorization": f"Bearer {access_token}"},
                json=payload,
            )
        response.raise_for_status()
        return response.json()

    async def list_history(self, access_token: str, start_history_id: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                self.history_url,
                headers={"Authorization": f"Bearer {access_token}"},
                params={"startHistoryId": start_history_id},
            )
        if response.status_code == 404:
            return {"history": [], "historyId": start_history_id, "reset_required": True}
        response.raise_for_status()
        payload = response.json()
        payload["reset_required"] = False
        return payload

    async def get_message_metadata(self, access_token: str, message_id: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                self.message_url_template.format(message_id=message_id),
                headers={"Authorization": f"Bearer {access_token}"},
                params={
                    "format": "metadata",
                    "metadataHeaders": ["Subject", "From", "To", "Message-ID"],
                },
            )
        response.raise_for_status()
        return response.json()


class OutlookOAuthClient:
    graph_base = "https://graph.microsoft.com/v1.0"

    def __init__(self, request: Request) -> None:
        self.client_id = os.environ.get("JEAN_OUTLOOK_CLIENT_ID", "")
        self.client_secret = os.environ.get("JEAN_OUTLOOK_CLIENT_SECRET", "")
        self.tenant = os.environ.get("JEAN_OUTLOOK_TENANT_ID", "common")
        self.redirect_uri = _derive_url(
            request,
            "/connectors/providers/outlook/callback",
            "JEAN_OUTLOOK_REDIRECT_URI",
        )
        self.notification_url = _derive_url(
            request,
            "/connectors/providers/outlook/notifications",
            "JEAN_OUTLOOK_NOTIFICATION_URL",
        )
        self.lifecycle_url = _derive_url(
            request,
            "/connectors/providers/outlook/lifecycle",
            "JEAN_OUTLOOK_LIFECYCLE_URL",
        )
        self.scopes = os.environ.get(
            "JEAN_OUTLOOK_SCOPES",
            "offline_access openid profile https://graph.microsoft.com/Mail.Read",
        ).split()

    @property
    def authorize_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/authorize"

    @property
    def token_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token"

    def validate(self) -> None:
        if not self.client_id or not self.client_secret:
            raise HTTPException(status_code=500, detail="Missing Outlook OAuth client credentials")

    def authorization_redirect(self, state: str) -> str:
        self.validate()
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "response_mode": "query",
                "scope": " ".join(self.scopes),
                "state": state,
            }
        )
        return f"{self.authorize_url}?{query}"

    async def exchange_code(self, code: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                self.token_url,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "redirect_uri": self.redirect_uri,
                    "grant_type": "authorization_code",
                    "scope": " ".join(self.scopes),
                },
            )
        response.raise_for_status()
        return response.json()

    async def refresh_access_token(self, refresh_token: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                self.token_url,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                    "scope": " ".join(self.scopes),
                },
            )
        response.raise_for_status()
        return response.json()

    async def get_me(self, access_token: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                f"{self.graph_base}/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        response.raise_for_status()
        return response.json()

    async def create_subscription(self, access_token: str, client_state: str) -> dict[str, Any]:
        self.validate()
        expiration = (_now() + timedelta(days=2)).isoformat().replace("+00:00", "Z")
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{self.graph_base}/subscriptions",
                headers={"Authorization": f"Bearer {access_token}"},
                json={
                    "changeType": "created",
                    "notificationUrl": self.notification_url,
                    "lifecycleNotificationUrl": self.lifecycle_url,
                    "resource": "me/messages",
                    "expirationDateTime": expiration,
                    "clientState": client_state,
                },
            )
        response.raise_for_status()
        return response.json()

    async def renew_subscription(
        self,
        access_token: str,
        subscription_id: str,
    ) -> dict[str, Any]:
        self.validate()
        expiration = (_now() + timedelta(days=2)).isoformat().replace("+00:00", "Z")
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.patch(
                f"{self.graph_base}/subscriptions/{subscription_id}",
                headers={"Authorization": f"Bearer {access_token}"},
                json={"expirationDateTime": expiration},
            )
        response.raise_for_status()
        return response.json()

    async def get_message(self, access_token: str, message_id: str) -> dict[str, Any]:
        self.validate()
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                f"{self.graph_base}/me/messages/{message_id}",
                headers={"Authorization": f"Bearer {access_token}"},
                params={
                    "$select": "id,conversationId,subject,receivedDateTime,internetMessageId,from,toRecipients",
                },
            )
        response.raise_for_status()
        return response.json()


async def _gmail_access_token(request: Request, connection: ProviderConnection) -> tuple[str, ProviderConnection]:
    client = GmailOAuthClient(request)
    if connection.access_token and connection.token_expires_at and connection.token_expires_at > _now():
        return connection.access_token, connection

    if not connection.refresh_token:
        raise HTTPException(status_code=400, detail="Missing Gmail refresh token")

    refreshed = await client.refresh_access_token(connection.refresh_token)
    updated = connection.model_copy(
        update={
            "access_token": refreshed["access_token"],
            "refresh_token": refreshed.get("refresh_token", connection.refresh_token),
            "token_expires_at": _now() + timedelta(seconds=refreshed.get("expires_in", 3600)),
            "updated_at": _now(),
        }
    )
    _connection_store().upsert(updated)
    return updated.access_token, updated


async def _outlook_access_token(request: Request, connection: ProviderConnection) -> tuple[str, ProviderConnection]:
    client = OutlookOAuthClient(request)
    if connection.access_token and connection.token_expires_at and connection.token_expires_at > _now():
        return connection.access_token, connection

    if not connection.refresh_token:
        raise HTTPException(status_code=400, detail="Missing Outlook refresh token")

    refreshed = await client.refresh_access_token(connection.refresh_token)
    updated = connection.model_copy(
        update={
            "access_token": refreshed["access_token"],
            "refresh_token": refreshed.get("refresh_token", connection.refresh_token),
            "token_expires_at": _now() + timedelta(seconds=refreshed.get("expires_in", 3600)),
            "updated_at": _now(),
        }
    )
    _connection_store().upsert(updated)
    return updated.access_token, updated


def _gmail_event_from_message(
    connection: ProviderConnection,
    message: dict[str, Any],
) -> BusinessEvent:
    headers = message.get("payload", {}).get("headers", [])
    label_ids = message.get("labelIds", [])
    subject = _extract_header(headers, "Subject")
    provider_message_id = _extract_header(headers, "Message-ID") or message.get("id", "")
    action = "email_sent" if "SENT" in label_ids else "email_received"
    timestamp_ms = int(message.get("internalDate") or 0)
    timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc) if timestamp_ms else _now()

    return BusinessEvent(
        type=EventType.CUSTOM,
        app="Gmail",
        timestamp=timestamp,
        process_context=connection.process_context,
        session_id=_provider_session_id(connection, timestamp),
        workstation_id=connection.workstation_id,
        payload={
            "action": action,
            "provider": "gmail",
            "mailbox": connection.mailbox,
            "provider_message_id": provider_message_id,
            "thread_id": message.get("threadId", ""),
            "subject": subject,
            "labels": label_ids,
            "reference_id": provider_message_id or message.get("threadId", ""),
        },
    )


def _outlook_event_from_message(
    connection: ProviderConnection,
    message: dict[str, Any],
) -> BusinessEvent:
    received = message.get("receivedDateTime")
    timestamp = datetime.fromisoformat(received.replace("Z", "+00:00")) if received else _now()
    from_address = (
        message.get("from", {})
        .get("emailAddress", {})
        .get("address", "")
    )
    action = "email_sent" if from_address.strip().lower() == connection.mailbox.strip().lower() else "email_received"
    provider_message_id = message.get("internetMessageId", "") or message.get("id", "")

    return BusinessEvent(
        type=EventType.CUSTOM,
        app="Outlook",
        timestamp=timestamp,
        process_context=connection.process_context,
        session_id=_provider_session_id(connection, timestamp),
        workstation_id=connection.workstation_id,
        payload={
            "action": action,
            "provider": "outlook",
            "mailbox": connection.mailbox,
            "provider_message_id": provider_message_id,
            "thread_id": message.get("conversationId", ""),
            "subject": message.get("subject", ""),
            "reference_id": provider_message_id or message.get("conversationId", ""),
        },
    )


class GmailPubSubEnvelope(BaseModel):
    message: dict[str, Any]
    subscription: str = Field(default="")


class OutlookNotificationCollection(BaseModel):
    value: list[dict[str, Any]] = Field(default_factory=list)


@router.get("/providers/gmail/oauth/start", name="gmail_oauth_start")
async def gmail_oauth_start(
    request: Request,
    process_context: str = Query(...),
    workstation_id: str = Query(default="gmail-provider"),
    session_hint: str = Query(default=""),
) -> RedirectResponse:
    payload = {
        "provider": "gmail",
        "process_context": process_context,
        "workstation_id": workstation_id,
        "session_hint": session_hint,
        "nonce": secrets.token_urlsafe(12),
    }
    state = _state_codec().dumps(payload)
    client = GmailOAuthClient(request)
    return RedirectResponse(url=client.authorization_redirect(state))


@router.get("/providers/gmail/oauth/callback", name="gmail_oauth_callback")
async def gmail_oauth_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
) -> HTMLResponse:
    state_payload = _state_codec().loads(state)
    client = GmailOAuthClient(request)
    token_payload = await client.exchange_code(code)
    profile = await client.get_profile(token_payload["access_token"])

    store = _connection_store()
    existing = store.find_by_mailbox("gmail", profile["emailAddress"])
    watch_payload = await client.start_watch(token_payload["access_token"])

    connection = ProviderConnection(
        id=existing.id if existing else str(uuid.uuid4()),
        provider="gmail",
        mailbox=profile["emailAddress"],
        process_context=state_payload["process_context"],
        workstation_id=state_payload["workstation_id"],
        session_hint=state_payload.get("session_hint", ""),
        access_token=token_payload["access_token"],
        refresh_token=token_payload.get("refresh_token", existing.refresh_token if existing else ""),
        token_expires_at=_now() + timedelta(seconds=token_payload.get("expires_in", 3600)),
        scopes=token_payload.get("scope", "").split(),
        metadata={
            **(existing.metadata if existing else {}),
            "gmail_profile": profile,
        },
        gmail_history_id=str(watch_payload.get("historyId") or profile.get("historyId") or ""),
        gmail_watch_expiration=datetime.fromtimestamp(
            int(watch_payload["expiration"]) / 1000,
            tz=timezone.utc,
        ) if watch_payload.get("expiration") else None,
        created_at=existing.created_at if existing else _now(),
        updated_at=_now(),
    )
    store.upsert(connection)

    return HTMLResponse(
        "<html><body><h1>Jean-Marc Gmail integration connected</h1>"
        f"<p>Mailbox: {connection.mailbox}</p>"
        f"<p>Process context: {connection.process_context}</p>"
        "<p>You can close this window.</p></body></html>"
    )


@router.post("/providers/gmail/webhooks")
async def gmail_webhooks(req: GmailPubSubEnvelope, request: Request) -> dict[str, Any]:
    raw_message = req.message.get("data", "")
    if not raw_message:
        return {"accepted": 0, "events": 0}

    payload = json.loads(_base64url_decode(raw_message).decode("utf-8"))
    mailbox = payload.get("emailAddress", "")
    history_id = str(payload.get("historyId", ""))
    store = _connection_store()
    connection = store.find_by_mailbox("gmail", mailbox)
    if connection is None:
        raise HTTPException(status_code=404, detail=f"No Gmail connection found for {mailbox!r}")

    access_token, connection = await _gmail_access_token(request, connection)
    client = GmailOAuthClient(request)
    history_response = await client.list_history(access_token, connection.gmail_history_id or history_id)
    if history_response.get("reset_required"):
        updated = connection.model_copy(update={"gmail_history_id": history_id, "updated_at": _now()})
        store.upsert(updated)
        return {"accepted": 1, "events": 0, "reset_required": True}

    events: list[BusinessEvent] = []
    for history_item in history_response.get("history", []):
        for added in history_item.get("messagesAdded", []):
            message_stub = added.get("message", {})
            if not message_stub.get("id"):
                continue
            metadata = await client.get_message_metadata(access_token, message_stub["id"])
            events.append(_gmail_event_from_message(connection, metadata))

    updated = connection.model_copy(
        update={
            "gmail_history_id": str(history_response.get("historyId") or history_id),
            "updated_at": _now(),
        }
    )
    store.upsert(updated)

    result = await _ingest_handler(events)
    return {"accepted": 1, "events": len(events), "result": result}


@router.post("/providers/gmail/watch/renew")
async def renew_gmail_watch(
    request: Request,
    connection_id: str,
    _: None = Depends(require_auth),
) -> dict[str, Any]:
    store = _connection_store()
    connection = store.get(connection_id)
    if connection is None or connection.provider != "gmail":
        raise HTTPException(status_code=404, detail=f"Gmail connection {connection_id!r} not found")

    access_token, connection = await _gmail_access_token(request, connection)
    watch_payload = await GmailOAuthClient(request).start_watch(access_token)
    updated = connection.model_copy(
        update={
            "gmail_history_id": str(watch_payload.get("historyId") or connection.gmail_history_id),
            "gmail_watch_expiration": datetime.fromtimestamp(
                int(watch_payload["expiration"]) / 1000,
                tz=timezone.utc,
            ) if watch_payload.get("expiration") else connection.gmail_watch_expiration,
            "updated_at": _now(),
        }
    )
    store.upsert(updated)
    return {
        "connection_id": connection_id,
        "mailbox": updated.mailbox,
        "history_id": updated.gmail_history_id,
        "watch_expiration": updated.gmail_watch_expiration,
    }


@router.get("/providers/outlook/oauth/start", name="outlook_oauth_start")
async def outlook_oauth_start(
    request: Request,
    process_context: str = Query(...),
    workstation_id: str = Query(default="outlook-provider"),
    session_hint: str = Query(default=""),
) -> RedirectResponse:
    payload = {
        "provider": "outlook",
        "process_context": process_context,
        "workstation_id": workstation_id,
        "session_hint": session_hint,
        "nonce": secrets.token_urlsafe(12),
    }
    state = _state_codec().dumps(payload)
    client = OutlookOAuthClient(request)
    return RedirectResponse(url=client.authorization_redirect(state))


@router.get("/providers/outlook/callback", name="outlook_oauth_callback")
async def outlook_oauth_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
) -> HTMLResponse:
    state_payload = _state_codec().loads(state)
    client = OutlookOAuthClient(request)
    token_payload = await client.exchange_code(code)
    me = await client.get_me(token_payload["access_token"])
    mailbox = me.get("mail") or me.get("userPrincipalName") or me.get("id")
    store = _connection_store()
    existing = store.find_by_mailbox("outlook", mailbox)
    client_state = secrets.token_urlsafe(24)
    subscription = await client.create_subscription(token_payload["access_token"], client_state)

    connection = ProviderConnection(
        id=existing.id if existing else str(uuid.uuid4()),
        provider="outlook",
        mailbox=mailbox,
        process_context=state_payload["process_context"],
        workstation_id=state_payload["workstation_id"],
        session_hint=state_payload.get("session_hint", ""),
        access_token=token_payload["access_token"],
        refresh_token=token_payload.get("refresh_token", existing.refresh_token if existing else ""),
        token_expires_at=_now() + timedelta(seconds=token_payload.get("expires_in", 3600)),
        scopes=token_payload.get("scope", "").split(),
        metadata={
            **(existing.metadata if existing else {}),
            "outlook_profile": me,
        },
        outlook_subscription_id=subscription["id"],
        outlook_subscription_expiration=datetime.fromisoformat(
            subscription["expirationDateTime"].replace("Z", "+00:00")
        ) if subscription.get("expirationDateTime") else None,
        outlook_client_state=client_state,
        created_at=existing.created_at if existing else _now(),
        updated_at=_now(),
    )
    store.upsert(connection)

    return HTMLResponse(
        "<html><body><h1>Jean-Marc Outlook integration connected</h1>"
        f"<p>Mailbox: {connection.mailbox}</p>"
        f"<p>Process context: {connection.process_context}</p>"
        "<p>You can close this window.</p></body></html>"
    )


@router.post("/providers/outlook/notifications", response_model=None)
async def outlook_notifications(
    request: Request,
    req: OutlookNotificationCollection | None = None,
    validationToken: str | None = Query(default=None),
) -> PlainTextResponse | dict[str, Any]:
    if validationToken is not None:
        return PlainTextResponse(validationToken, media_type="text/plain")

    notifications = req.value if req else []
    events: list[BusinessEvent] = []
    renewed: list[str] = []

    for item in notifications:
        subscription_id = item.get("subscriptionId", "")
        connection = _connection_store().find_by_outlook_subscription(subscription_id)
        if connection is None:
            continue

        if item.get("clientState") and item.get("clientState") != connection.outlook_client_state:
            log.warning("Rejected Outlook notification due to clientState mismatch", subscription_id=subscription_id)
            continue

        lifecycle_event = item.get("lifecycleEvent", "")
        if lifecycle_event == "reauthorizationRequired":
            access_token, connection = await _outlook_access_token(request, connection)
            subscription = await OutlookOAuthClient(request).renew_subscription(
                access_token,
                connection.outlook_subscription_id,
            )
            updated = connection.model_copy(
                update={
                    "outlook_subscription_expiration": datetime.fromisoformat(
                        subscription["expirationDateTime"].replace("Z", "+00:00")
                    ),
                    "updated_at": _now(),
                }
            )
            _connection_store().upsert(updated)
            renewed.append(subscription_id)
            continue

        resource_data = item.get("resourceData", {})
        message_id = resource_data.get("id", "")
        if not message_id:
            continue

        access_token, connection = await _outlook_access_token(request, connection)
        message = await OutlookOAuthClient(request).get_message(access_token, message_id)
        events.append(_outlook_event_from_message(connection, message))

    result = await _ingest_handler(events) if events else {"accepted": 0}
    return {"accepted": 1, "events": len(events), "renewed": renewed, "result": result}


@router.post("/providers/outlook/lifecycle", response_model=None)
async def outlook_lifecycle(
    request: Request,
    req: OutlookNotificationCollection | None = None,
    validationToken: str | None = Query(default=None),
) -> PlainTextResponse | dict[str, Any]:
    if validationToken is not None:
        return PlainTextResponse(validationToken, media_type="text/plain")
    notifications = req.value if req else []
    handled = 0
    for item in notifications:
        if item.get("lifecycleEvent") != "reauthorizationRequired":
            continue
        subscription_id = item.get("subscriptionId", "")
        connection = _connection_store().find_by_outlook_subscription(subscription_id)
        if connection is None:
            continue
        access_token, connection = await _outlook_access_token(request, connection)
        subscription = await OutlookOAuthClient(request).renew_subscription(
            access_token,
            connection.outlook_subscription_id,
        )
        updated = connection.model_copy(
            update={
                "outlook_subscription_expiration": datetime.fromisoformat(
                    subscription["expirationDateTime"].replace("Z", "+00:00")
                ),
                "updated_at": _now(),
            }
        )
        _connection_store().upsert(updated)
        handled += 1
    return {"accepted": 1, "handled": handled}


@router.post("/providers/outlook/subscriptions/renew")
async def renew_outlook_subscription(
    request: Request,
    connection_id: str,
    _: None = Depends(require_auth),
) -> dict[str, Any]:
    store = _connection_store()
    connection = store.get(connection_id)
    if connection is None or connection.provider != "outlook":
        raise HTTPException(status_code=404, detail=f"Outlook connection {connection_id!r} not found")
    access_token, connection = await _outlook_access_token(request, connection)
    subscription = await OutlookOAuthClient(request).renew_subscription(
        access_token,
        connection.outlook_subscription_id,
    )
    updated = connection.model_copy(
        update={
            "outlook_subscription_expiration": datetime.fromisoformat(
                subscription["expirationDateTime"].replace("Z", "+00:00")
            ),
            "updated_at": _now(),
        }
    )
    store.upsert(updated)
    return {
        "connection_id": updated.id,
        "mailbox": updated.mailbox,
        "subscription_id": updated.outlook_subscription_id,
        "subscription_expiration": updated.outlook_subscription_expiration,
    }


@router.get("/providers/connections", response_model=list[ProviderConnectionSummary])
async def list_provider_connections(_: None = Depends(require_auth)) -> list[ProviderConnectionSummary]:
    return [_summary(item) for item in _connection_store().list()]


@router.delete("/providers/connections/{connection_id}")
async def delete_provider_connection(connection_id: str, _: None = Depends(require_auth)) -> dict[str, Any]:
    store = _connection_store()
    existing = store.get(connection_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Provider connection {connection_id!r} not found")
    store.delete(connection_id)
    return {"deleted": True, "connection_id": connection_id, "provider": existing.provider}
