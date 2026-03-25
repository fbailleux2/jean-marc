"""Process connectors for structured ERP events and operator annotations."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime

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
