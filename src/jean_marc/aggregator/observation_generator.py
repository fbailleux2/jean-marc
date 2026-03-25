"""Observation generation and dispatch for Jean-Marc."""

from __future__ import annotations

import os

import httpx
import structlog

from jean_marc.aggregator.analysis_exporter import AnalysisExporter
from jean_marc.models import FieldObservation, PatternHypothesis, ProcedureDefinition, ProcessAnalysis

log = structlog.get_logger()

_DEFAULT_THRESHOLD = 0.7
_VALIDATOR_URL_ENV = "JEAN_VALIDATOR_URL"
_THRESHOLD_ENV = "JEAN_OBS_THRESHOLD"


class ObservationGenerator:
    """Turns analysis outputs into validation-ready observations."""

    def __init__(self, threshold: float | None = None) -> None:
        if threshold is not None:
            self.threshold = threshold
        else:
            raw = os.environ.get(_THRESHOLD_ENV)
            self.threshold = float(raw) if raw else _DEFAULT_THRESHOLD
        self._exporter = AnalysisExporter()

    def generate(self, hypotheses: list[PatternHypothesis]) -> list[FieldObservation]:
        """Backward-compatible fallback based only on high-confidence patterns."""

        observations: list[FieldObservation] = []
        for hyp in hypotheses:
            if hyp.confidence < self.threshold:
                continue

            event_seq = " -> ".join(event.value for event in hyp.pattern)
            observations.append(
                FieldObservation(
                    process_context=hyp.process_context,
                    declared_procedure="Undocumented — auto-generated",
                    observed_behavior=f"Recurring sequence detected {hyp.frequency}x: {event_seq}",
                    gap_score=hyp.confidence,
                    supporting_patterns=[hyp.id],
                    examples=[event_seq],
                )
            )
        return observations

    def generate_from_analysis(
        self,
        analysis: ProcessAnalysis,
        hypotheses: list[PatternHypothesis],
        procedure: ProcedureDefinition | None = None,
    ) -> list[FieldObservation]:
        """Create one rich observation for a process analysis."""

        relevant_hypotheses = [
            hypothesis
            for hypothesis in hypotheses
            if hypothesis.process_context == analysis.process_context
        ]
        pattern_confidence = (
            max((hypothesis.confidence for hypothesis in relevant_hypotheses), default=0.0)
        )
        gap_score = max(analysis.divergence_score, pattern_confidence)
        if gap_score < self.threshold:
            return []

        declared_text = (
            procedure.declared_procedure
            if procedure and procedure.declared_procedure
            else "Undocumented — auto-generated"
        )
        if procedure and procedure.steps:
            declared_text = declared_text or " -> ".join(step.label for step in procedure.steps)

        observation = FieldObservation(
            process_context=analysis.process_context,
            declared_procedure=declared_text,
            observed_behavior=analysis.summary,
            gap_score=round(gap_score, 4),
            supporting_patterns=[hypothesis.id for hypothesis in relevant_hypotheses],
            observed_steps=analysis.observed_steps,
            decisions=analysis.decisions,
            irritants=analysis.irritants,
            input_artifacts=analysis.input_artifacts,
            output_artifacts=analysis.output_artifacts,
            business_rules=analysis.business_rules,
            recommendations=analysis.recommendations,
            examples=analysis.summary and [analysis.summary] or [],
            metadata={
                "coverage_score": analysis.coverage_score,
                "analysis_id": analysis.id,
                "procedure_id": analysis.procedure_id,
                "process_map_mermaid": (
                    analysis.process_map_mermaid or self._exporter.to_mermaid(analysis)
                ),
                "analysis_report_markdown": self._exporter.to_markdown(analysis, procedure),
            },
        )
        return [observation]


class ObservationDispatcher:
    """POSTs observations to jean-marc-validator in fire-and-forget mode."""

    def __init__(self, validator_url: str | None = None) -> None:
        self.validator_url = validator_url or os.environ.get(_VALIDATOR_URL_ENV) or ""

    async def dispatch(self, observation: FieldObservation) -> None:
        if not self.validator_url:
            return

        url = f"{self.validator_url.rstrip('/')}/observations/register"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.post(
                    url,
                    content=observation.model_dump_json(),
                    headers={"Content-Type": "application/json"},
                )
                response.raise_for_status()
            log.info("Observation dispatched to validator", obs_id=observation.id, url=url)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Failed to dispatch observation to validator",
                obs_id=observation.id,
                url=url,
                error=str(exc),
            )
