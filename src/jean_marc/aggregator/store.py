"""Pluggable persistence for Jean-Marc aggregator data."""

from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from typing import Any

import structlog

from jean_marc.models import BusinessEvent, ProcedureDefinition, ProcessAnalysis, SessionTrace

log = structlog.get_logger()


class AbstractStore(ABC):
    """Persistence interface for Jean-Marc aggregator state."""

    @abstractmethod
    async def save_events(self, events: list[BusinessEvent]) -> None:
        ...

    @abstractmethod
    async def save_traces(self, traces: list[SessionTrace]) -> None:
        ...

    @abstractmethod
    async def load_traces(self, process_context: str | None = None) -> list[SessionTrace]:
        ...

    @abstractmethod
    async def save_procedure(self, procedure: ProcedureDefinition) -> None:
        ...

    @abstractmethod
    async def get_procedure(self, process_context: str) -> ProcedureDefinition | None:
        ...

    @abstractmethod
    async def list_procedures(self) -> list[ProcedureDefinition]:
        ...

    @abstractmethod
    async def save_analysis(self, analysis: ProcessAnalysis) -> None:
        ...

    @abstractmethod
    async def get_analysis(self, process_context: str) -> ProcessAnalysis | None:
        ...

    @abstractmethod
    async def close(self) -> None:
        ...


class InMemoryStore(AbstractStore):
    """In-memory store for development and tests."""

    def __init__(self) -> None:
        self._events: list[BusinessEvent] = []
        self._traces: dict[str, SessionTrace] = {}
        self._procedures: dict[str, ProcedureDefinition] = {}
        self._analyses: dict[str, ProcessAnalysis] = {}

    async def save_events(self, events: list[BusinessEvent]) -> None:
        self._events.extend(events)

    async def save_traces(self, traces: list[SessionTrace]) -> None:
        for trace in traces:
            self._traces[trace.session_id] = trace

    async def load_traces(self, process_context: str | None = None) -> list[SessionTrace]:
        traces = list(self._traces.values())
        if process_context:
            traces = [trace for trace in traces if trace.process_context == process_context]
        return traces

    async def save_procedure(self, procedure: ProcedureDefinition) -> None:
        self._procedures[procedure.process_context] = procedure

    async def get_procedure(self, process_context: str) -> ProcedureDefinition | None:
        return self._procedures.get(process_context)

    async def list_procedures(self) -> list[ProcedureDefinition]:
        return list(self._procedures.values())

    async def save_analysis(self, analysis: ProcessAnalysis) -> None:
        self._analyses[analysis.process_context] = analysis

    async def get_analysis(self, process_context: str) -> ProcessAnalysis | None:
        return self._analyses.get(process_context)

    async def close(self) -> None:
        return None

    @property
    def event_count(self) -> int:
        return len(self._events)


_CREATE_EVENTS = """
CREATE TABLE IF NOT EXISTS jean_marc_events (
    id              TEXT PRIMARY KEY,
    type            TEXT NOT NULL,
    app             TEXT NOT NULL,
    timestamp       TIMESTAMPTZ NOT NULL,
    session_id      TEXT NOT NULL,
    process_context TEXT NOT NULL,
    workstation_id  TEXT NOT NULL,
    payload         JSONB NOT NULL,
    schema_version  TEXT NOT NULL
)
"""

_CREATE_TRACES = """
CREATE TABLE IF NOT EXISTS jean_marc_traces (
    session_id      TEXT PRIMARY KEY,
    process_context TEXT NOT NULL,
    workstation_id  TEXT NOT NULL,
    started_at      TIMESTAMPTZ NOT NULL,
    ended_at        TIMESTAMPTZ,
    events          JSONB NOT NULL,
    schema_version  TEXT NOT NULL
)
"""

_CREATE_PROCEDURES = """
CREATE TABLE IF NOT EXISTS jean_marc_procedures (
    process_context TEXT PRIMARY KEY,
    updated_at      TIMESTAMPTZ NOT NULL,
    data            JSONB NOT NULL
)
"""

_CREATE_ANALYSES = """
CREATE TABLE IF NOT EXISTS jean_marc_analyses (
    process_context TEXT PRIMARY KEY,
    generated_at    TIMESTAMPTZ NOT NULL,
    data            JSONB NOT NULL
)
"""


class PostgresStore(AbstractStore):
    """PostgreSQL-backed store using asyncpg."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._pool: Any = None

    async def connect(self) -> None:
        import asyncpg  # type: ignore[import]

        self._pool = await asyncpg.create_pool(self.dsn)
        async with self._pool.acquire() as conn:
            await conn.execute(_CREATE_EVENTS)
            await conn.execute(_CREATE_TRACES)
            await conn.execute(_CREATE_PROCEDURES)
            await conn.execute(_CREATE_ANALYSES)
        log.info("PostgresStore connected", dsn=self.dsn.split("@")[-1])

    async def save_events(self, events: list[BusinessEvent]) -> None:
        if not events or self._pool is None:
            return
        async with self._pool.acquire() as conn:
            await conn.executemany(
                """INSERT INTO jean_marc_events
                   (id, type, app, timestamp, session_id, process_context,
                    workstation_id, payload, schema_version)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9)
                   ON CONFLICT (id) DO NOTHING""",
                [
                    (
                        event.id,
                        event.type.value,
                        event.app,
                        event.timestamp,
                        event.session_id,
                        event.process_context,
                        event.workstation_id,
                        json.dumps(event.payload),
                        event.schema_version,
                    )
                    for event in events
                ],
            )

    async def save_traces(self, traces: list[SessionTrace]) -> None:
        if not traces or self._pool is None:
            return
        async with self._pool.acquire() as conn:
            await conn.executemany(
                """INSERT INTO jean_marc_traces
                   (session_id, process_context, workstation_id, started_at, ended_at, events, schema_version)
                   VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7)
                   ON CONFLICT (session_id) DO UPDATE SET
                     process_context = EXCLUDED.process_context,
                     workstation_id = EXCLUDED.workstation_id,
                     started_at = EXCLUDED.started_at,
                     ended_at = EXCLUDED.ended_at,
                     events = EXCLUDED.events,
                     schema_version = EXCLUDED.schema_version""",
                [
                    (
                        trace.session_id,
                        trace.process_context,
                        trace.workstation_id,
                        trace.started_at,
                        trace.ended_at,
                        json.dumps([event.model_dump(mode="json") for event in trace.events]),
                        trace.schema_version,
                    )
                    for trace in traces
                ],
            )

    async def load_traces(self, process_context: str | None = None) -> list[SessionTrace]:
        if self._pool is None:
            return []
        query = (
            "SELECT session_id, process_context, workstation_id, started_at, ended_at, "
            "events, schema_version FROM jean_marc_traces"
        )
        params: list[Any] = []
        if process_context:
            query += " WHERE process_context = $1"
            params.append(process_context)

        async with self._pool.acquire() as conn:
            rows = await conn.fetch(query, *params)

        traces: list[SessionTrace] = []
        for row in rows:
            raw_events = json.loads(row["events"])
            traces.append(
                SessionTrace(
                    session_id=row["session_id"],
                    process_context=row["process_context"],
                    workstation_id=row["workstation_id"],
                    started_at=row["started_at"],
                    ended_at=row["ended_at"],
                    events=[BusinessEvent.model_validate(event) for event in raw_events],
                    schema_version=row["schema_version"],
                )
            )
        return traces

    async def save_procedure(self, procedure: ProcedureDefinition) -> None:
        if self._pool is None:
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO jean_marc_procedures (process_context, updated_at, data)
                   VALUES ($1,$2,$3::jsonb)
                   ON CONFLICT (process_context) DO UPDATE SET
                     updated_at = EXCLUDED.updated_at,
                     data = EXCLUDED.data""",
                procedure.process_context,
                procedure.updated_at,
                procedure.model_dump_json(),
            )

    async def get_procedure(self, process_context: str) -> ProcedureDefinition | None:
        if self._pool is None:
            return None
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT data FROM jean_marc_procedures WHERE process_context = $1",
                process_context,
            )
        if row is None:
            return None
        return ProcedureDefinition.model_validate_json(row["data"])

    async def list_procedures(self) -> list[ProcedureDefinition]:
        if self._pool is None:
            return []
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("SELECT data FROM jean_marc_procedures ORDER BY updated_at DESC")
        return [ProcedureDefinition.model_validate_json(row["data"]) for row in rows]

    async def save_analysis(self, analysis: ProcessAnalysis) -> None:
        if self._pool is None:
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO jean_marc_analyses (process_context, generated_at, data)
                   VALUES ($1,$2,$3::jsonb)
                   ON CONFLICT (process_context) DO UPDATE SET
                     generated_at = EXCLUDED.generated_at,
                     data = EXCLUDED.data""",
                analysis.process_context,
                analysis.generated_at,
                analysis.model_dump_json(),
            )

    async def get_analysis(self, process_context: str) -> ProcessAnalysis | None:
        if self._pool is None:
            return None
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT data FROM jean_marc_analyses WHERE process_context = $1",
                process_context,
            )
        if row is None:
            return None
        return ProcessAnalysis.model_validate_json(row["data"])

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()
            self._pool = None


def make_store() -> AbstractStore:
    """Build the configured store from environment variables."""

    store_type = os.environ.get("JEAN_STORE", "memory").lower()
    if store_type == "postgres":
        dsn = os.environ.get("JEAN_PG_DSN", "postgresql://jean_marc:jean_marc@localhost/jean_marc")
        return PostgresStore(dsn)
    return InMemoryStore()
