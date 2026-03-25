"""Pluggable persistence for Jean-Marc aggregator data."""

from __future__ import annotations

from datetime import datetime
import json
import os
from abc import ABC, abstractmethod
from typing import Any

import structlog

from jean_marc.models import BusinessEvent, ProcedureDefinition, ProcessAnalysis, SessionTrace

log = structlog.get_logger()


def _decode_json_value(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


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
    async def list_analyses(self) -> list[ProcessAnalysis]:
        ...

    @abstractmethod
    async def replace_analyses(self, analyses: list[ProcessAnalysis]) -> None:
        ...

    @abstractmethod
    async def export_workstation_data(self, workstation_id: str) -> dict[str, Any]:
        ...

    @abstractmethod
    async def erase_workstation_data(self, workstation_id: str) -> dict[str, Any]:
        ...

    @abstractmethod
    async def purge_before(self, before: datetime) -> dict[str, Any]:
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

    async def list_analyses(self) -> list[ProcessAnalysis]:
        return list(self._analyses.values())

    async def replace_analyses(self, analyses: list[ProcessAnalysis]) -> None:
        self._analyses = {analysis.process_context: analysis for analysis in analyses}

    async def export_workstation_data(self, workstation_id: str) -> dict[str, Any]:
        events = [event for event in self._events if event.workstation_id == workstation_id]
        traces = [trace for trace in self._traces.values() if trace.workstation_id == workstation_id]
        return {
            "workstation_id": workstation_id,
            "event_count": len(events),
            "trace_count": len(traces),
            "process_contexts": sorted({trace.process_context for trace in traces}),
            "events": [event.model_dump(mode="json") for event in events],
            "traces": [trace.model_dump(mode="json") for trace in traces],
        }

    async def erase_workstation_data(self, workstation_id: str) -> dict[str, Any]:
        before_events = len(self._events)
        traces_to_remove = [
            session_id
            for session_id, trace in self._traces.items()
            if trace.workstation_id == workstation_id
        ]
        removed_contexts = {
            self._traces[session_id].process_context
            for session_id in traces_to_remove
        }
        self._events = [event for event in self._events if event.workstation_id != workstation_id]
        for session_id in traces_to_remove:
            self._traces.pop(session_id, None)
        return {
            "workstation_id": workstation_id,
            "deleted_events": before_events - len(self._events),
            "deleted_traces": len(traces_to_remove),
            "affected_contexts": sorted(removed_contexts),
        }

    async def purge_before(self, before: datetime) -> dict[str, Any]:
        before_events = len(self._events)
        self._events = [event for event in self._events if event.timestamp >= before]
        deleted_traces = 0
        retained_traces: dict[str, SessionTrace] = {}
        for session_id, trace in self._traces.items():
            retained_events = [event for event in trace.events if event.timestamp >= before]
            if not retained_events:
                deleted_traces += 1
                continue

            retained_traces[session_id] = trace.model_copy(
                update={
                    "started_at": retained_events[0].timestamp,
                    "ended_at": retained_events[-1].timestamp if trace.ended_at else None,
                    "events": retained_events,
                }
            )
        self._traces = retained_traces
        return {
            "deleted_events": before_events - len(self._events),
            "deleted_traces": deleted_traces,
            "before": before.isoformat(),
        }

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
            raw_events = _decode_json_value(row["events"])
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

    async def list_analyses(self) -> list[ProcessAnalysis]:
        if self._pool is None:
            return []
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("SELECT data FROM jean_marc_analyses ORDER BY generated_at DESC")
        return [ProcessAnalysis.model_validate_json(row["data"]) for row in rows]

    async def replace_analyses(self, analyses: list[ProcessAnalysis]) -> None:
        if self._pool is None:
            return
        async with self._pool.acquire() as conn:
            await conn.execute("DELETE FROM jean_marc_analyses")
            if analyses:
                await conn.executemany(
                    """INSERT INTO jean_marc_analyses (process_context, generated_at, data)
                       VALUES ($1,$2,$3::jsonb)""",
                    [
                        (
                            analysis.process_context,
                            analysis.generated_at,
                            analysis.model_dump_json(),
                        )
                        for analysis in analyses
                    ],
                )

    async def export_workstation_data(self, workstation_id: str) -> dict[str, Any]:
        if self._pool is None:
            return {
                "workstation_id": workstation_id,
                "event_count": 0,
                "trace_count": 0,
                "process_contexts": [],
                "events": [],
                "traces": [],
            }
        async with self._pool.acquire() as conn:
            event_rows = await conn.fetch(
                """SELECT id, type, app, timestamp, session_id, process_context, workstation_id, payload, schema_version
                   FROM jean_marc_events WHERE workstation_id = $1 ORDER BY timestamp ASC""",
                workstation_id,
            )
            trace_rows = await conn.fetch(
                """SELECT session_id, process_context, workstation_id, started_at, ended_at, events, schema_version
                   FROM jean_marc_traces WHERE workstation_id = $1 ORDER BY started_at ASC""",
                workstation_id,
            )

        events = [
            BusinessEvent.model_validate(
                {
                    "id": row["id"],
                    "type": row["type"],
                    "app": row["app"],
                    "timestamp": row["timestamp"],
                    "session_id": row["session_id"],
                    "process_context": row["process_context"],
                    "workstation_id": row["workstation_id"],
                    "payload": _decode_json_value(row["payload"]),
                    "schema_version": row["schema_version"],
                }
            )
            for row in event_rows
        ]
        traces = [
            SessionTrace(
                session_id=row["session_id"],
                process_context=row["process_context"],
                workstation_id=row["workstation_id"],
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                events=[
                    BusinessEvent.model_validate(event)
                    for event in _decode_json_value(row["events"])
                ],
                schema_version=row["schema_version"],
            )
            for row in trace_rows
        ]
        return {
            "workstation_id": workstation_id,
            "event_count": len(events),
            "trace_count": len(traces),
            "process_contexts": sorted({trace.process_context for trace in traces}),
            "events": [event.model_dump(mode="json") for event in events],
            "traces": [trace.model_dump(mode="json") for trace in traces],
        }

    async def erase_workstation_data(self, workstation_id: str) -> dict[str, Any]:
        if self._pool is None:
            return {
                "workstation_id": workstation_id,
                "deleted_events": 0,
                "deleted_traces": 0,
                "affected_contexts": [],
            }
        exported = await self.export_workstation_data(workstation_id)
        async with self._pool.acquire() as conn:
            deleted_events = await conn.execute(
                "DELETE FROM jean_marc_events WHERE workstation_id = $1",
                workstation_id,
            )
            deleted_traces = await conn.execute(
                "DELETE FROM jean_marc_traces WHERE workstation_id = $1",
                workstation_id,
            )
        return {
            "workstation_id": workstation_id,
            "deleted_events": int(deleted_events.split()[-1]),
            "deleted_traces": int(deleted_traces.split()[-1]),
            "affected_contexts": exported["process_contexts"],
        }

    async def purge_before(self, before: datetime) -> dict[str, Any]:
        if self._pool is None:
            return {"deleted_events": 0, "deleted_traces": 0, "before": before.isoformat()}
        async with self._pool.acquire() as conn:
            trace_rows = await conn.fetch(
                """SELECT session_id, started_at, ended_at, events, schema_version
                   FROM jean_marc_traces"""
            )
            deleted_events = await conn.execute(
                "DELETE FROM jean_marc_events WHERE timestamp < $1",
                before,
            )

            trace_updates: list[tuple[datetime, datetime | None, str, str, str]] = []
            trace_ids_to_delete: list[str] = []
            for row in trace_rows:
                raw_events = _decode_json_value(row["events"])
                retained_events: list[BusinessEvent] = []
                for raw_event in raw_events:
                    event = BusinessEvent.model_validate(raw_event)
                    if event.timestamp >= before:
                        retained_events.append(event)
                if not retained_events:
                    trace_ids_to_delete.append(row["session_id"])
                    continue

                trace_updates.append(
                    (
                        retained_events[0].timestamp,
                        retained_events[-1].timestamp if row["ended_at"] else None,
                        json.dumps([event.model_dump(mode="json") for event in retained_events]),
                        row["schema_version"],
                        row["session_id"],
                    )
                )

            if trace_ids_to_delete:
                await conn.executemany(
                    "DELETE FROM jean_marc_traces WHERE session_id = $1",
                    [(session_id,) for session_id in trace_ids_to_delete],
                )

            if trace_updates:
                await conn.executemany(
                    """UPDATE jean_marc_traces
                       SET started_at = $1,
                           ended_at = $2,
                           events = $3::jsonb,
                           schema_version = $4
                       WHERE session_id = $5""",
                    trace_updates,
                )
        return {
            "deleted_events": int(deleted_events.split()[-1]),
            "deleted_traces": len(trace_ids_to_delete),
            "before": before.isoformat(),
        }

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
