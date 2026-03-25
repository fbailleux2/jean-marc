"""Human-readable exports for Jean-Marc process analyses."""

from __future__ import annotations

from jean_marc.models import ProcessAnalysis, ProcedureDefinition


class AnalysisExporter:
    """Render process analyses into Mermaid or Markdown."""

    def to_mermaid(self, analysis: ProcessAnalysis) -> str:
        if not analysis.observed_steps:
            return "flowchart TD\n  start([No observed steps yet])"

        lines = ["flowchart TD"]
        for index, step in enumerate(analysis.observed_steps, start=1):
            node = f"s{index}"
            label = f"{step.position}. {step.label}".replace('"', "'")
            lines.append(f'  {node}["{label}"]')
            if index > 1:
                lines.append(f"  s{index - 1} --> {node}")
        return "\n".join(lines)

    def to_markdown(
        self,
        analysis: ProcessAnalysis,
        procedure: ProcedureDefinition | None = None,
    ) -> str:
        lines: list[str] = [f"# Process Report — {analysis.process_context}", ""]
        if procedure:
            lines.extend(
                [
                    "## Declared Procedure",
                    procedure.declared_procedure or "_No declared procedure text provided._",
                    "",
                ]
            )

        lines.extend(
            [
                "## Summary",
                analysis.summary or "_No summary available._",
                "",
                f"- Coverage score: {analysis.coverage_score:.2f}",
                f"- Divergence score: {analysis.divergence_score:.2f}",
                "",
                "## Observed Steps",
            ]
        )
        if analysis.observed_steps:
            for step in analysis.observed_steps:
                duration = (
                    f"{step.average_duration_seconds:.1f}s avg"
                    if step.average_duration_seconds is not None
                    else "duration n/a"
                )
                lines.append(f"- {step.position}. {step.label} [{step.app}] — {step.frequency}x, {duration}")
        else:
            lines.append("- None")

        lines.extend(["", "## Decisions"])
        if analysis.decisions:
            for decision in analysis.decisions:
                lines.append(f"- {decision.step_label}: {decision.question} ({decision.frequency}x)")
                for rule in decision.rules[:3]:
                    lines.append(f"  - if {rule.condition} -> {rule.outcome}")
        else:
            lines.append("- None")

        lines.extend(["", "## Irritants"])
        if analysis.irritants:
            for irritant in analysis.irritants:
                lines.append(f"- {irritant.title}: {irritant.description}")
        else:
            lines.append("- None")

        lines.extend(["", "## Recommendations"])
        if analysis.recommendations:
            for recommendation in analysis.recommendations:
                lines.append(f"- {recommendation.title}: {recommendation.description}")
        else:
            lines.append("- None")

        return "\n".join(lines)
