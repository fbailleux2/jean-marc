"""Process connectors for structured ERP events and operator annotations."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator

from jean_marc.models import BusinessEvent, EventType

router = APIRouter(tags=["connectors"])

_IngestHandler = Callable[[list[BusinessEvent]], Awaitable[dict]]


async def _default_ingest(events: list[BusinessEvent]) -> dict:
    return {"accepted": len(events), "events": [event.model_dump(mode="json") for event in events]}


_ingest_handler: _IngestHandler = _default_ingest


def set_ingest_handler(handler: _IngestHandler) -> None:
    """Override how connector events are forwarded to the aggregator pipeline."""

    global _ingest_handler
    _ingest_handler = handler


def _timestamp_or_now(value: datetime | None) -> datetime:
    return value or datetime.now(timezone.utc)


class ERPEventSchema(BaseModel):
    """Validated ERP event payload with a strict allowlist."""

    invoice_id: str = Field(description="Unique invoice identifier")
    amount: float = Field(description="Invoice amount")
    status: str = Field(description="ERP status, for example EXCEPTION or PENDING")
    timestamp: datetime = Field(description="Event timestamp from the ERP system")
    supplier_code: str = Field(description="Pseudonymous supplier identifier")

    model_config = {"extra": "ignore"}

    @field_validator("invoice_id", "supplier_code")
    @classmethod
    def non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be empty")
        return value.strip()


class ERPIngestRequest(BaseModel):
    workstation_id: str = Field(default="erp-connector")
    session_id: str
    process_context: str = Field(default="invoice-exception")
    event: ERPEventSchema


class AnnotationIngestRequest(BaseModel):
    workstation_id: str = Field(default="annotation-connector")
    session_id: str
    process_context: str
    app: str = Field(default="FlowFabric-Inbox")
    text: str
    tags: list[str] = Field(default_factory=list)

    @field_validator("text")
    @classmethod
    def text_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be empty")
        return value.strip()


class EmailIngestRequest(BaseModel):
    workstation_id: str = Field(default="email-connector")
    session_id: str
    process_context: str
    app: str = Field(default="Outlook")
    timestamp: datetime | None = None
    direction: str = Field(default="inbound")
    subject: str = Field(default="")
    thread_id: str = Field(default="")
    intent: str = Field(default="")
    reference_id: str = Field(default="")

    @field_validator("direction")
    @classmethod
    def direction_supported(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned not in {"inbound", "outbound"}:
            raise ValueError("direction must be 'inbound' or 'outbound'")
        return cleaned


class GmailMessageIngestRequest(BaseModel):
    workstation_id: str = Field(default="gmail-connector")
    session_id: str
    process_context: str
    timestamp: datetime | None = None
    mailbox: str = Field(default="")
    message_id: str
    thread_id: str = Field(default="")
    subject: str = Field(default="")
    labels: list[str] = Field(default_factory=list)
    snippet: str = Field(default="")
    reference_id: str = Field(default="")

    @field_validator("message_id")
    @classmethod
    def gmail_message_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message_id must not be empty")
        return value.strip()


class OutlookMessageIngestRequest(BaseModel):
    workstation_id: str = Field(default="outlook-connector")
    session_id: str
    process_context: str
    timestamp: datetime | None = None
    mailbox: str = Field(default="")
    internet_message_id: str
    conversation_id: str = Field(default="")
    subject: str = Field(default="")
    folder: str = Field(default="Inbox")
    categories: list[str] = Field(default_factory=list)
    reference_id: str = Field(default="")

    @field_validator("internet_message_id")
    @classmethod
    def outlook_message_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("internet_message_id must not be empty")
        return value.strip()


class DocumentIngestRequest(BaseModel):
    workstation_id: str = Field(default="document-connector")
    session_id: str
    process_context: str
    app: str = Field(default="document-connector")
    timestamp: datetime | None = None
    action: str = Field(default="open")
    document_kind: str = Field(default="document")
    format: str = Field(default="pdf")
    document_id: str = Field(default="")
    reference_id: str = Field(default="")

    @field_validator("action")
    @classmethod
    def action_supported(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned not in {"open", "export"}:
            raise ValueError("action must be 'open' or 'export'")
        return cleaned


class LookupIngestRequest(BaseModel):
    workstation_id: str = Field(default="lookup-connector")
    session_id: str
    process_context: str
    app: str = Field(default="lookup-connector")
    timestamp: datetime | None = None
    system: str
    query: str = Field(default="")
    reference_id: str = Field(default="")

    @field_validator("system")
    @classmethod
    def system_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("system must not be empty")
        return value.strip()


class ApprovalIngestRequest(BaseModel):
    workstation_id: str = Field(default="approval-connector")
    session_id: str
    process_context: str
    app: str = Field(default="approval-connector")
    timestamp: datetime | None = None
    status: str = Field(default="requested")
    approver: str = Field(default="")
    reference_id: str = Field(default="")

    @field_validator("status")
    @classmethod
    def status_supported(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned not in {"requested", "received"}:
            raise ValueError("status must be 'requested' or 'received'")
        return cleaned


def map_erp_to_business_event(req: ERPIngestRequest) -> BusinessEvent:
    """Map an ERP request to a BusinessEvent."""

    return BusinessEvent(
        type=EventType.ERP_EVENT,
        app="erp-connector",
        timestamp=req.event.timestamp,
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={
            "invoice_id": req.event.invoice_id,
            "amount": req.event.amount,
            "status": req.event.status,
            "supplier_code": req.event.supplier_code,
        },
    )


def map_annotation_to_business_event(req: AnnotationIngestRequest) -> BusinessEvent:
    """Map an operator note to a BusinessEvent."""

    return BusinessEvent(
        type=EventType.ANNOTATION,
        app=req.app,
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={"text": req.text, "tags": req.tags},
    )


def map_email_to_business_event(req: EmailIngestRequest) -> BusinessEvent:
    """Map a structured email signal to a BusinessEvent."""

    return BusinessEvent(
        type=EventType.CUSTOM,
        app=req.app,
        timestamp=_timestamp_or_now(req.timestamp),
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={
            "action": "email_received" if req.direction == "inbound" else "email_sent",
            "subject": req.subject,
            "thread_id": req.thread_id,
            "intent": req.intent,
            "reference_id": req.reference_id,
        },
    )


def map_gmail_to_business_event(req: GmailMessageIngestRequest) -> BusinessEvent:
    """Map a Gmail message signal to a BusinessEvent."""

    normalized_labels = [label.strip() for label in req.labels if label.strip()]
    direction = "outbound" if any(label.upper() == "SENT" for label in normalized_labels) else "inbound"
    return BusinessEvent(
        type=EventType.CUSTOM,
        app="Gmail",
        timestamp=_timestamp_or_now(req.timestamp),
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={
            "action": "email_received" if direction == "inbound" else "email_sent",
            "provider": "gmail",
            "mailbox": req.mailbox,
            "provider_message_id": req.message_id,
            "thread_id": req.thread_id,
            "subject": req.subject,
            "labels": normalized_labels,
            "snippet": req.snippet,
            "reference_id": req.reference_id,
        },
    )


def map_outlook_to_business_event(req: OutlookMessageIngestRequest) -> BusinessEvent:
    """Map an Outlook message signal to a BusinessEvent."""

    folder = req.folder.strip() or "Inbox"
    direction = "outbound" if folder.lower() in {"sent items", "sentitems", "drafts"} else "inbound"
    normalized_categories = [category.strip() for category in req.categories if category.strip()]
    return BusinessEvent(
        type=EventType.CUSTOM,
        app="Outlook",
        timestamp=_timestamp_or_now(req.timestamp),
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={
            "action": "email_received" if direction == "inbound" else "email_sent",
            "provider": "outlook",
            "mailbox": req.mailbox,
            "provider_message_id": req.internet_message_id,
            "thread_id": req.conversation_id,
            "subject": req.subject,
            "folder": folder,
            "categories": normalized_categories,
            "reference_id": req.reference_id,
        },
    )


def map_document_to_business_event(req: DocumentIngestRequest) -> BusinessEvent:
    """Map a document interaction to a BusinessEvent."""

    return BusinessEvent(
        type=EventType.CUSTOM,
        app=req.app,
        timestamp=_timestamp_or_now(req.timestamp),
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={
            "action": "document_opened" if req.action == "open" else "document_exported",
            "document_kind": req.document_kind,
            "format": req.format,
            "document_id": req.document_id,
            "reference_id": req.reference_id,
        },
    )


def map_lookup_to_business_event(req: LookupIngestRequest) -> BusinessEvent:
    """Map a lookup/search signal to a BusinessEvent."""

    return BusinessEvent(
        type=EventType.CUSTOM,
        app=req.app,
        timestamp=_timestamp_or_now(req.timestamp),
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={
            "action": "lookup",
            "system": req.system,
            "query": req.query,
            "reference_id": req.reference_id,
        },
    )


def map_approval_to_business_event(req: ApprovalIngestRequest) -> BusinessEvent:
    """Map an approval state transition to a BusinessEvent."""

    return BusinessEvent(
        type=EventType.CUSTOM,
        app=req.app,
        timestamp=_timestamp_or_now(req.timestamp),
        process_context=req.process_context,
        session_id=req.session_id,
        workstation_id=req.workstation_id,
        payload={
            "action": "approval_requested" if req.status == "requested" else "approval_received",
            "approver": req.approver,
            "reference_id": req.reference_id,
        },
    )


def _map_to_business_event(req: ERPIngestRequest) -> BusinessEvent:
    """Backward-compatible alias used by legacy tests."""

    return map_erp_to_business_event(req)


@router.post("/erp/events", status_code=201)
async def ingest_erp_event(req: ERPIngestRequest) -> dict:
    """Validate, map and ingest an ERP event into the main pipeline."""

    event = map_erp_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}


@router.post("/annotations", status_code=201)
async def ingest_annotation(req: AnnotationIngestRequest) -> dict:
    """Validate, map and ingest an operator annotation."""

    event = map_annotation_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}


@router.post("/email/events", status_code=201)
async def ingest_email_event(req: EmailIngestRequest) -> dict:
    """Validate, map and ingest a structured email event."""

    event = map_email_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}


@router.post("/gmail/messages", status_code=201)
async def ingest_gmail_message(req: GmailMessageIngestRequest) -> dict:
    """Validate, map and ingest a Gmail message event."""

    event = map_gmail_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}


@router.post("/outlook/messages", status_code=201)
async def ingest_outlook_message(req: OutlookMessageIngestRequest) -> dict:
    """Validate, map and ingest an Outlook message event."""

    event = map_outlook_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}


@router.post("/documents/events", status_code=201)
async def ingest_document_event(req: DocumentIngestRequest) -> dict:
    """Validate, map and ingest a structured document event."""

    event = map_document_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}


@router.post("/lookups/events", status_code=201)
async def ingest_lookup_event(req: LookupIngestRequest) -> dict:
    """Validate, map and ingest a structured lookup event."""

    event = map_lookup_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}


@router.post("/approvals/events", status_code=201)
async def ingest_approval_event(req: ApprovalIngestRequest) -> dict:
    """Validate, map and ingest a structured approval event."""

    event = map_approval_to_business_event(req)
    result = await _ingest_handler([event])
    return {"event_id": event.id, "type": event.type, "payload": event.payload, **result}
