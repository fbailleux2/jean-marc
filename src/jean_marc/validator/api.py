"""Jean-Marc validator FastAPI application."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any
from typing import AsyncGenerator

import structlog
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, Field, field_validator

from jean_marc.auth import require_auth
from jean_marc.bridges.flowfabric import FlowFabricBridge
from jean_marc.corpus_feeder.adapter import make_adapter
from jean_marc.corpus_feeder.pipeline import CorpusPipeline
from jean_marc.models import (
    ArtifactIO,
    BusinessRule,
    DecisionPoint,
    FieldObservation,
    Irritant,
    ObservedStep,
    ProcessRecommendation,
    ProcedureState,
)
from jean_marc.validator.store import InMemoryObservationStore, ObservationStore, make_obs_store

log = structlog.get_logger()

_store: ObservationStore = InMemoryObservationStore()
_pipeline: CorpusPipeline = CorpusPipeline()
_bridge: FlowFabricBridge = FlowFabricBridge()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    global _store
    _store = make_obs_store()
    await _store.open()
    log.info("jean-marc-validator started", store=type(_store).__name__)

    kfabric = make_adapter()
    if await kfabric.health():
        log.info("KFabric health check passed", adapter=type(kfabric).__name__)
    else:
        log.warning("KFabric health check failed — corpus submission may not work", adapter=type(kfabric).__name__)

    yield
    await _store.close()


app = FastAPI(title="jean-marc-validator", version="1.0.0", lifespan=_lifespan)
Instrumentator().instrument(app).expose(app)


class ApproveRequest(BaseModel):
    validator_id: str = Field(description="Identifier of the human validator")

    @field_validator("validator_id")
    @classmethod
    def non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("validator_id must not be empty")
        return value.strip()


class RejectRequest(BaseModel):
    rejection_reason: str = Field(description="Why this observation is rejected")
    validator_id: str = Field(default="", description="Identifier of the human validator")


class EnrichObservationRequest(BaseModel):
    declared_procedure: str | None = None
    observed_behavior: str | None = None
    observed_steps: list[ObservedStep] | None = None
    decisions: list[DecisionPoint] | None = None
    irritants: list[Irritant] | None = None
    input_artifacts: list[ArtifactIO] | None = None
    output_artifacts: list[ArtifactIO] | None = None
    business_rules: list[BusinessRule] | None = None
    recommendations: list[ProcessRecommendation] | None = None
    examples: list[str] | None = None
    metadata: dict[str, Any] | None = None


async def _get_or_404(obs_id: str) -> FieldObservation:
    observation = await _store.get(obs_id)
    if observation is None:
        raise HTTPException(status_code=404, detail=f"Observation {obs_id!r} not found")
    return observation


@app.get("/health")
async def health() -> dict:
    observations = await _store.list()
    return {"status": "ok", "observations": len(observations)}


@app.get("/observations", response_model=list[FieldObservation])
async def list_observations(
    state: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[FieldObservation]:
    observations = await _store.list(state)
    return observations[offset : offset + limit]


@app.post("/observations/register", response_model=FieldObservation, status_code=201)
async def register_observation_route(observation: FieldObservation) -> FieldObservation:
    await _store.save(observation)
    log.info("Observation registered", obs_id=observation.id, process_context=observation.process_context)
    return observation


@app.post("/observations/{obs_id}/enrich", response_model=FieldObservation)
async def enrich_observation(
    obs_id: str,
    req: EnrichObservationRequest,
    _: None = Depends(require_auth),
) -> FieldObservation:
    observation = await _get_or_404(obs_id)
    updates = req.model_dump(exclude_none=True)
    metadata = {**observation.metadata, **updates.pop("metadata", {})}
    payload = observation.model_dump(mode="json")
    payload.update(updates)
    payload["metadata"] = metadata
    enriched = FieldObservation.model_validate(payload)
    await _store.update(enriched)
    log.info("Observation enriched", obs_id=obs_id)
    return enriched


@app.post("/observations/{obs_id}/approve", response_model=FieldObservation)
async def approve_observation(
    obs_id: str,
    req: ApproveRequest,
    _: None = Depends(require_auth),
) -> FieldObservation:
    observation = await _get_or_404(obs_id)
    if observation.state == ProcedureState.VALIDATED:
        raise HTTPException(status_code=409, detail="Observation is already VALIDATED")

    validated = observation.model_copy(
        update={
            "state": ProcedureState.VALIDATED,
            "validated_at": datetime.now(timezone.utc),
            "validated_by": req.validator_id,
        }
    )
    corpus_id = await _pipeline.run(validated)
    validated = validated.model_copy(
        update={
            "metadata": {
                **validated.metadata,
                "corpus_entry_id": corpus_id,
            }
        }
    )
    await _store.update(validated)
    await _bridge.notify(validated)
    log.info("Observation approved", obs_id=obs_id, validator_id=req.validator_id, corpus_entry_id=corpus_id)
    return validated


@app.post("/observations/{obs_id}/reject", response_model=FieldObservation)
async def reject_observation(
    obs_id: str,
    req: RejectRequest,
    _: None = Depends(require_auth),
) -> FieldObservation:
    observation = await _get_or_404(obs_id)
    if observation.state == ProcedureState.VALIDATED:
        raise HTTPException(status_code=409, detail="A VALIDATED observation cannot be rejected")

    metadata = dict(observation.metadata)
    metadata["rejection_reason"] = req.rejection_reason
    if req.validator_id:
        metadata["rejected_by"] = req.validator_id
    rejected = observation.model_copy(update={"state": ProcedureState.OBSERVED, "metadata": metadata})
    await _store.update(rejected)
    log.info("Observation rejected", obs_id=obs_id, reason=req.rejection_reason)
    return rejected


class _WebhookAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class FlowFabricWebhookRequest(BaseModel):
    observation_id: str
    action: _WebhookAction
    validator_id: str = Field(default="flowfabric")
    reason: str = Field(default="")


@app.post("/webhook/flowfabric", response_model=FieldObservation)
async def flowfabric_webhook(req: FlowFabricWebhookRequest) -> FieldObservation:
    observation = await _get_or_404(req.observation_id)

    if req.action == _WebhookAction.APPROVE:
        if observation.state == ProcedureState.VALIDATED:
            raise HTTPException(status_code=409, detail="Observation is already VALIDATED")
        validated = observation.model_copy(
            update={
                "state": ProcedureState.VALIDATED,
                "validated_at": datetime.now(timezone.utc),
                "validated_by": req.validator_id,
            }
        )
        corpus_id = await _pipeline.run(validated)
        validated = validated.model_copy(
            update={"metadata": {**validated.metadata, "corpus_entry_id": corpus_id}}
        )
        await _store.update(validated)
        await _bridge.notify(validated)
        return validated

    if observation.state == ProcedureState.VALIDATED:
        raise HTTPException(status_code=409, detail="A VALIDATED observation cannot be rejected")
    rejected = observation.model_copy(
        update={
            "state": ProcedureState.OBSERVED,
            "metadata": {
                **observation.metadata,
                "rejection_reason": req.reason,
                "rejected_by": req.validator_id,
            },
        }
    )
    await _store.update(rejected)
    return rejected


def register_observation(observation: FieldObservation) -> None:
    if isinstance(_store, InMemoryObservationStore):
        _store.raw()[observation.id] = observation
        return
    raise RuntimeError("register_observation() is only supported with InMemoryObservationStore")


def get_store() -> ObservationStore:
    return _store


def set_store(store: ObservationStore) -> None:
    global _store
    _store = store


def set_pipeline(pipeline: CorpusPipeline) -> None:
    global _pipeline
    _pipeline = pipeline


def set_bridge(bridge: FlowFabricBridge) -> None:
    global _bridge
    _bridge = bridge


@app.get("/", include_in_schema=False)
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/ui/")


import pathlib as _pathlib

_static_dir = _pathlib.Path(__file__).parent / "static"
_static_dir.mkdir(exist_ok=True)
app.mount("/ui", StaticFiles(directory=str(_static_dir), html=True), name="ui")
