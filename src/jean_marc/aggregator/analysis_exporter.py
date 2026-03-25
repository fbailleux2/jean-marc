"""Human-readable exports for Jean-Marc process analyses."""

from __future__ import annotations

import re
from xml.sax.saxutils import escape

from jean_marc.models import ProcessAnalysis, ProcedureDefinition


class AnalysisExporter:
    """Render process analyses into Mermaid, BPMN, or Markdown."""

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

    def to_bpmn(
        self,
        analysis: ProcessAnalysis,
        procedure: ProcedureDefinition | None = None,
    ) -> str:
        process_id = self._slug(analysis.process_context) or "process"
        process_name = escape(procedure.name if procedure else analysis.process_context)
        documentation = escape(analysis.summary or "No summary available.")

        if not analysis.observed_steps:
            return (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
                'id="Definitions_JeanMarc">\n'
                f'  <bpmn:process id="Process_{process_id}" name="{process_name}" isExecutable="false">\n'
                f"    <bpmn:documentation>{documentation}</bpmn:documentation>\n"
                '    <bpmn:startEvent id="StartEvent_1" name="No observed steps yet"/>\n'
                "  </bpmn:process>\n"
                "</bpmn:definitions>\n"
            )

        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            'id="Definitions_JeanMarc">',
            f'  <bpmn:process id="Process_{process_id}" name="{process_name}" isExecutable="false">',
            f"    <bpmn:documentation>{documentation}</bpmn:documentation>",
            '    <bpmn:startEvent id="StartEvent_1" name="Start"/>',
        ]

        for index, step in enumerate(analysis.observed_steps, start=1):
            task_name = escape(step.label)
            task_id = f"Task_{index}"
            lines.append(f'    <bpmn:task id="{task_id}" name="{task_name}"/>')

        if analysis.decisions:
            lines.append(
                f'    <bpmn:exclusiveGateway id="Gateway_1" name="{escape("Decision review")}"/>'
            )
            lines.append(
                f'    <bpmn:userTask id="Task_Decisions" name="{escape("Resolve hidden decisions")}"/>'
            )

        lines.append('    <bpmn:endEvent id="EndEvent_1" name="End"/>')

        flow_index = 1
        previous = "StartEvent_1"
        for index, _step in enumerate(analysis.observed_steps, start=1):
            current = f"Task_{index}"
            lines.append(
                f'    <bpmn:sequenceFlow id="Flow_{flow_index}" sourceRef="{previous}" targetRef="{current}"/>'
            )
            previous = current
            flow_index += 1

        if analysis.decisions:
            lines.append(
                f'    <bpmn:sequenceFlow id="Flow_{flow_index}" sourceRef="{previous}" targetRef="Gateway_1"/>'
            )
            flow_index += 1
            lines.append(
                f'    <bpmn:sequenceFlow id="Flow_{flow_index}" sourceRef="Gateway_1" targetRef="Task_Decisions"/>'
            )
            flow_index += 1
            previous = "Task_Decisions"

        lines.append(
            f'    <bpmn:sequenceFlow id="Flow_{flow_index}" sourceRef="{previous}" targetRef="EndEvent_1"/>'
        )
        lines.extend(["  </bpmn:process>", "</bpmn:definitions>"])
        return "\n".join(lines) + "\n"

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

    def _slug(self, value: str) -> str:
        return re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_")
