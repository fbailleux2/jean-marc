"""Jean-Marc aggregator FastAPI application."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncGenerator

import structlog
from fastapi import Depends, FastAPI, HTTPException
from prometheus_fastapi_instrumentator import Instrumentator

from jean_marc.aggregator.anonymizer import Anonymizer
from jean_marc.aggregator.observation_generator import ObservationDispatcher, ObservationGenerator
from jean_marc.aggregator.pattern_detector import PatternDetector
from jean_marc.aggregator.process_analyzer import ProcessAnalyzer
from jean_marc.aggregator.store import AbstractStore, InMemoryStore, make_store
from jean_marc.auth import require_auth
from jean_marc.connectors.erp_webhook import router as connector_router
from jean_marc.connectors.erp_webhook import set_ingest_handler
from jean_marc.models import BusinessEvent, PatternHypothesis, ProcedureDefinition, ProcessAnalysis, SessionTrace

log = structlog.get_logger()

_anonymizer = Anonymizer()
_detector = PatternDetector(window_size=3, min_frequency=2)
_obs_generator = ObservationGenerator()
_obs_dispatcher = ObservationDispatcher()
_process_analyzer = ProcessAnalyzer()
_patterns: list[PatternHypothesis] = []
_store: AbstractStore = InMemoryStore()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    global _store
    _store = make_store()
    if hasattr(_store, "connect"):
        await _store.connect()
    set_ingest_handler(_ingest_from_connector)
    log.info("jean-marc-aggregator started", store=type(_store).__name__)
    yield
    await _store.close()


app = FastAPI(title="jean-marc-aggregator", version="1.0.0", lifespan=_lifespan)
Instrumentator().instrument(app).expose(app)

app.include_router(
    connector_router,
    prefix="/connectors",
    dependencies=[Depends(require_auth)],
)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "store": type(_store).__name__}


@app.post("/ingest", status_code=202)
async def ingest(events: list[BusinessEvent], _: None = Depends(require_auth)) -> dict:
    return await _ingest_events(events)


@app.get("/patterns", response_model=list[PatternHypothesis])
async def list_patterns(process_context: str | None = None) -> list[PatternHypothesis]:
    if process_context:
        return [pattern for pattern in _patterns if pattern.process_context == process_context]
    return _patterns


@app.post("/procedures/register", response_model=ProcedureDefinition, status_code=201)
async def register_procedure(
    procedure: ProcedureDefinition,
    _: None = Depends(require_auth),
) -> ProcedureDefinition:
    await _store.save_procedure(procedure)
    traces = await _store.load_traces(procedure.process_context)
    patterns = [pattern for pattern in _patterns if pattern.process_context == procedure.process_context]
    analysis = _process_analyzer.analyze(traces, patterns, procedure)
    await _store.save_analysis(analysis)
    return procedure


@app.get("/procedures", response_model=list[ProcedureDefinition])
async def list_procedures() -> list[ProcedureDefinition]:
    return await _store.list_procedures()


@app.get("/procedures/{process_context}", response_model=ProcedureDefinition)
async def get_procedure(process_context: str) -> ProcedureDefinition:
    procedure = await _store.get_procedure(process_context)
    if procedure is None:
        raise HTTPException(status_code=404, detail=f"Procedure {process_context!r} not found")
    return procedure


@app.get("/analysis/{process_context}", response_model=ProcessAnalysis)
async def get_analysis(process_context: str) -> ProcessAnalysis:
    analysis = await _store.get_analysis(process_context)
    if analysis is None:
        raise HTTPException(status_code=404, detail=f"Analysis {process_context!r} not found")
    return analysis


async def _ingest_from_connector(events: list[BusinessEvent]) -> dict:
    """Internal adapter used by connectors."""

    return await _ingest_events(events)


async def _ingest_events(events: list[BusinessEvent]) -> dict:
    """Shared ingest path for agents and connector routes."""

    if not events:
        return {"accepted": 0, "patterns_detected": 0, "analyses_updated": 0, "observations_generated": 0}

    clean = _anonymizer.anonymize_many(events)
    await _store.save_events(clean)

    all_traces = await _store.load_traces()
    existing_by_session = {trace.session_id: trace for trace in all_traces}
    updated_contexts: set[str] = set()
    merged_traces: list[SessionTrace] = []

    grouped: dict[str, list[BusinessEvent]] = {}
    for event in clean:
        grouped.setdefault(event.session_id, []).append(event)

    for session_id, session_events in grouped.items():
        ordered = sorted(session_events, key=lambda event: event.timestamp)
        existing = existing_by_session.get(session_id)
        merged_events = ordered
        if existing is not None:
            merged_events = sorted(
                [*existing.events, *ordered],
                key=lambda event: (event.timestamp, event.id),
            )
            unique: dict[str, BusinessEvent] = {event.id: event for event in merged_events}
            merged_events = list(sorted(unique.values(), key=lambda event: (event.timestamp, event.id)))

        trace = SessionTrace(
            session_id=session_id,
            workstation_id=ordered[0].workstation_id if existing is None else existing.workstation_id,
            process_context=ordered[0].process_context if existing is None else existing.process_context,
            started_at=merged_events[0].timestamp,
            ended_at=merged_events[-1].timestamp,
            events=merged_events,
        )
        merged_traces.append(trace)
        updated_contexts.add(trace.process_context)
        existing_by_session[session_id] = trace

    await _store.save_traces(merged_traces)

    global _patterns
    all_traces = list(existing_by_session.values())
    _patterns = _detector.detect(all_traces)

    analyses_updated = 0
    observations_generated = 0
    for process_context in sorted(updated_contexts):
        procedure = await _store.get_procedure(process_context)
        ctx_traces = [trace for trace in all_traces if trace.process_context == process_context]
        ctx_patterns = [pattern for pattern in _patterns if pattern.process_context == process_context]
        analysis = _process_analyzer.analyze(ctx_traces, ctx_patterns, procedure)
        await _store.save_analysis(analysis)
        analyses_updated += 1

        observations = _obs_generator.generate_from_analysis(analysis, ctx_patterns, procedure)
        observations_generated += len(observations)
        for observation in observations:
            asyncio.create_task(_obs_dispatcher.dispatch(observation))

    log.info(
        "Ingested events",
        count=len(clean),
        patterns_detected=len(_patterns),
        analyses_updated=analyses_updated,
        observations_generated=observations_generated,
    )
    return {
        "accepted": len(clean),
        "patterns_detected": len(_patterns),
        "analyses_updated": analyses_updated,
        "observations_generated": observations_generated,
    }
