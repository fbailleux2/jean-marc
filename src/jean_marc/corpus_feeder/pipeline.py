"""CorpusPipeline — end-to-end flow from validated observation to KFabric.

This module wires:
  FieldObservation (VALIDATED) → FeedRequest → KFabricAdapter → corpus entry ID

Usage::

    pipeline = CorpusPipeline()
    corpus_id = await pipeline.run(validated_observation)

The adapter is injectable for testing.  Default is MockKFabricAdapter.
"""

from __future__ import annotations

import structlog

from jean_marc.corpus_feeder.adapter import FeedRequest, KFabricAdapter, make_adapter
from jean_marc.models import FieldObservation, ProcedureState

log = structlog.get_logger()


class CorpusPipeline:
    """Submits a validated FieldObservation to KFabric.

    Args:
        adapter: KFabricAdapter implementation.  Defaults to MockKFabricAdapter.
    """

    def __init__(self, adapter: KFabricAdapter | None = None) -> None:
        self.adapter: KFabricAdapter = adapter or make_adapter()

    async def run(self, observation: FieldObservation) -> str:
        """Submit observation to KFabric.

        Returns the corpus entry ID assigned by KFabric.

        Raises:
            ValueError: if the observation is not in VALIDATED state.
        """
        if observation.state != ProcedureState.VALIDATED:
            raise ValueError(
                f"CorpusPipeline only accepts VALIDATED observations. "
                f"Got: {observation.state!r} (id={observation.id!r})"
            )

        enriched_observation = observation.model_copy(
            update={
                "metadata": {
                    **observation.metadata,
                    "machine_readable_bundle": {
                        "observed_steps": [step.model_dump(mode="json") for step in observation.observed_steps],
                        "decisions": [decision.model_dump(mode="json") for decision in observation.decisions],
                        "irritants": [irritant.model_dump(mode="json") for irritant in observation.irritants],
                        "input_artifacts": [artifact.model_dump(mode="json") for artifact in observation.input_artifacts],
                        "output_artifacts": [artifact.model_dump(mode="json") for artifact in observation.output_artifacts],
                        "business_rules": [rule.model_dump(mode="json") for rule in observation.business_rules],
                        "recommendations": [
                            recommendation.model_dump(mode="json")
                            for recommendation in observation.recommendations
                        ],
                        "examples": observation.examples,
                        "process_map_mermaid": observation.metadata.get("process_map_mermaid", ""),
                        "analysis_report_markdown": observation.metadata.get(
                            "analysis_report_markdown",
                            "",
                        ),
                    },
                }
            }
        )

        request = FeedRequest(enriched_observation)
        corpus_id = await self.adapter.submit(request)

        log.info(
            "Observation submitted to KFabric",
            observation_id=enriched_observation.id,
            corpus_entry_id=corpus_id,
            process_context=enriched_observation.process_context,
        )
        return corpus_id
