"""Process reconstruction and gap analysis for Jean-Marc."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import mean

from jean_marc.aggregator.analysis_exporter import AnalysisExporter
from jean_marc.models import (
    ArtifactDirection,
    ArtifactIO,
    ArtifactKind,
    BusinessEvent,
    BusinessRule,
    DecisionPoint,
    EventType,
    Irritant,
    IrritantKind,
    ObservedStep,
    PatternHypothesis,
    ProcessRecommendation,
    ProcedureDefinition,
    ProcedureStep,
    ProcessAnalysis,
    SessionTrace,
)

_EMAIL_APPS = {"outlook", "mail", "gmail"}
_SPREADSHEET_APPS = {"excel", "numbers", "sheets"}
_ERP_APPS = {"sap", "sage", "odoo", "erp-connector"}
_PDF_APPS = {"acrobat", "preview"}
_CONDITION_RE = re.compile(
    r"\b(?:if|when|si|quand)\b\s+(?P<condition>.+?)(?:,| alors | then | je | i )(?P<outcome>.+)",
    re.IGNORECASE,
)


@dataclass
class _StepBucket:
    label: str
    app: str
    positions: list[int] = field(default_factory=list)
    durations: list[float] = field(default_factory=list)
    event_types: set[EventType] = field(default_factory=set)
    trace_ids: set[str] = field(default_factory=set)
    notes: set[str] = field(default_factory=set)
    frequency: int = 0


class ProcessAnalyzer:
    """Turns raw traces into a machine-readable process map."""

    def __init__(self) -> None:
        self._exporter = AnalysisExporter()

    def analyze(
        self,
        traces: list[SessionTrace],
        patterns: list[PatternHypothesis],
        procedure: ProcedureDefinition | None = None,
    ) -> ProcessAnalysis:
        if not traces:
            process_context = procedure.process_context if procedure else "unknown"
            return ProcessAnalysis(
                process_context=process_context,
                procedure_id=procedure.id if procedure else None,
                procedure_name=procedure.name if procedure else None,
                declared_steps=procedure.steps if procedure else [],
                summary="No traces available yet for this process.",
            )

        process_context = traces[0].process_context
        observed_steps = self._aggregate_steps(traces)
        decisions = self._extract_decisions(traces, procedure)
        irritants = self._detect_irritants(traces)
        input_artifacts, output_artifacts = self._extract_artifacts(traces, procedure)
        business_rules = self._collect_business_rules(procedure, decisions)
        coverage_score = self._coverage_score(observed_steps, procedure)
        divergence_score = self._divergence_score(observed_steps, procedure, irritants)
        recommendations = self._build_recommendations(
            procedure=procedure,
            irritants=irritants,
            coverage_score=coverage_score,
            divergence_score=divergence_score,
        )

        analysis = ProcessAnalysis(
            process_context=process_context,
            procedure_id=procedure.id if procedure else None,
            procedure_name=procedure.name if procedure else None,
            declared_steps=procedure.steps if procedure else [],
            observed_steps=observed_steps,
            decisions=decisions,
            irritants=irritants,
            input_artifacts=input_artifacts,
            output_artifacts=output_artifacts,
            business_rules=business_rules,
            recommendations=recommendations,
            supporting_patterns=[p.id for p in patterns],
            coverage_score=coverage_score,
            divergence_score=divergence_score,
            summary=self._build_summary(
                observed_steps=observed_steps,
                decisions=decisions,
                irritants=irritants,
                procedure=procedure,
            ),
        )
        return analysis.model_copy(update={"process_map_mermaid": self._exporter.to_mermaid(analysis)})

    def _aggregate_steps(self, traces: list[SessionTrace]) -> list[ObservedStep]:
        buckets: dict[tuple[str, str], _StepBucket] = {}

        for trace in traces:
            steps = self._trace_steps(trace)
            for step in steps:
                key = (step["label"], step["app"])
                bucket = buckets.setdefault(key, _StepBucket(label=step["label"], app=step["app"]))
                bucket.positions.append(step["position"])
                if step["duration"] is not None:
                    bucket.durations.append(step["duration"])
                bucket.event_types.update(step["event_types"])
                bucket.trace_ids.add(trace.session_id)
                bucket.notes.update(step["notes"])
                bucket.frequency += 1

        observed_steps = [
            ObservedStep(
                position=max(1, round(mean(bucket.positions))),
                label=bucket.label,
                app=bucket.app,
                event_types=sorted(bucket.event_types, key=lambda e: e.value),
                frequency=bucket.frequency,
                average_duration_seconds=(
                    round(mean(bucket.durations), 2) if bucket.durations else None
                ),
                source_trace_ids=sorted(bucket.trace_ids),
                notes=sorted(bucket.notes),
            )
            for bucket in buckets.values()
        ]
        observed_steps.sort(key=lambda step: (step.position, step.label, step.app))
        return observed_steps

    def _trace_steps(self, trace: SessionTrace) -> list[dict]:
        events = sorted(trace.events, key=lambda event: event.timestamp)
        if not events:
            return []

        steps: list[dict] = []
        for index, event in enumerate(events, start=1):
            if event.type == EventType.APP_BLUR:
                continue

            label = self._event_label(event)
            duration = None
            if index < len(events):
                delta = (events[index].timestamp - event.timestamp).total_seconds()
                if delta >= 0:
                    duration = delta

            notes: list[str] = []
            if event.type == EventType.ANNOTATION and event.payload.get("text"):
                notes.append(str(event.payload["text"]))
            if event.type == EventType.ERP_EVENT and event.payload.get("status"):
                notes.append(f"erp_status={event.payload['status']}")

            steps.append(
                {
                    "position": len(steps) + 1,
                    "label": label,
                    "app": event.app,
                    "event_types": {event.type},
                    "duration": duration,
                    "notes": notes,
                }
            )
        return self._merge_adjacent_steps(steps)

    def _merge_adjacent_steps(self, steps: list[dict]) -> list[dict]:
        merged: list[dict] = []
        for step in steps:
            if merged and merged[-1]["label"] == step["label"] and merged[-1]["app"] == step["app"]:
                merged[-1]["event_types"].update(step["event_types"])
                if step["duration"] is not None:
                    durations = merged[-1].setdefault("_durations", [])
                    durations.append(step["duration"])
                merged[-1]["notes"].extend(step["notes"])
                continue
            if step["duration"] is not None:
                step["_durations"] = [step["duration"]]
            merged.append(step)

        for index, step in enumerate(merged, start=1):
            durations = step.pop("_durations", [])
            step["position"] = index
            step["duration"] = mean(durations) if durations else None
        return merged

    def _event_label(self, event: BusinessEvent) -> str:
        app = event.app or "unknown-app"
        if event.type == EventType.ERP_EVENT:
            status = str(event.payload.get("status", "")).strip()
            if status:
                return f"Process ERP event ({status.lower()})"
            return "Process ERP event"
        if event.type == EventType.ANNOTATION:
            return "Capture operator annotation"
        if event.type == EventType.CUSTOM:
            action = str(event.payload.get("action", "")).strip().lower()
            if action == "email_received":
                return "Review inbound email"
            if action == "email_sent":
                return "Send outbound email"
            if action == "document_opened":
                kind = str(event.payload.get("document_kind", "document")).strip().lower()
                return f"Review {kind}"
            if action == "document_exported":
                kind = str(event.payload.get("document_kind", "document")).strip().lower()
                return f"Export {kind}"
            if action == "lookup":
                system = str(event.payload.get("system", app)).strip()
                return f"Search in {system}"
            if action == "approval_requested":
                return "Request approval"
            if action == "approval_received":
                return "Receive approval"
            if action:
                return action.replace("_", " ").title()
        if event.type == EventType.APP_FOCUS:
            return f"Open {app}"
        if event.type == EventType.SAVE:
            return f"Save data in {app}"
        if event.type == EventType.SUBMIT:
            return f"Submit in {app}"
        if event.type == EventType.EXPORT:
            return f"Export from {app}"
        if event.type == EventType.PRINT:
            return f"Print from {app}"
        return f"{event.type.value.replace('_', ' ').title()} in {app}"

    def _extract_decisions(
        self,
        traces: list[SessionTrace],
        procedure: ProcedureDefinition | None,
    ) -> list[DecisionPoint]:
        decision_map: dict[tuple[str, str], DecisionPoint] = {}

        if procedure:
            for rule in procedure.decision_rules:
                key = ("Declared decision", rule.condition)
                decision_map[key] = DecisionPoint(
                    step_label="Declared decision",
                    question="What determines the next path?",
                    rules=[rule],
                    signals=[rule.condition],
                    frequency=1,
                )

        for trace in traces:
            for event in trace.events:
                if event.type == EventType.ERP_EVENT:
                    status = str(event.payload.get("status", "")).strip()
                    if status:
                        key = ("ERP triage", status.lower())
                        decision = decision_map.setdefault(
                            key,
                            DecisionPoint(
                                step_label="ERP triage",
                                question="How is the ERP case routed?",
                                signals=[f"status={status}"],
                            ),
                        )
                        decision.frequency += 1
                        decision.rules.append(
                            BusinessRule(
                                condition=f"status == {status}",
                                outcome=f"Route to {trace.process_context}",
                                rationale="Derived from structured ERP event",
                                confidence=0.8,
                                source="erp_event",
                            )
                        )

                if event.type == EventType.ANNOTATION:
                    text = str(event.payload.get("text", "")).strip()
                    if not text:
                        continue
                    match = _CONDITION_RE.search(text)
                    if not match:
                        continue
                    condition = match.group("condition").strip(" .")
                    outcome = match.group("outcome").strip(" .")
                    key = ("Operator judgement", condition.lower())
                    decision = decision_map.setdefault(
                        key,
                        DecisionPoint(
                            step_label="Operator judgement",
                            question="How does the operator decide what to do next?",
                            signals=[condition],
                        ),
                    )
                    decision.frequency += 1
                    decision.rules.append(
                        BusinessRule(
                            condition=condition,
                            outcome=outcome,
                            rationale="Captured from operator annotation",
                            confidence=0.9,
                            source="annotation",
                            examples=[text],
                        )
                    )

        decisions = list(decision_map.values())
        decisions.sort(key=lambda item: (-item.frequency, item.step_label, item.question))
        return decisions

    def _detect_irritants(self, traces: list[SessionTrace]) -> list[Irritant]:
        irritants: dict[tuple[IrritantKind, str], Irritant] = {}

        for trace in traces:
            events = sorted(trace.events, key=lambda event: event.timestamp)
            app_focuses = [event.app for event in events if event.type == EventType.APP_FOCUS]
            reference_to_apps: dict[str, set[str]] = defaultdict(set)

            if len(app_focuses) >= 3:
                switches = sum(1 for left, right in zip(app_focuses, app_focuses[1:]) if left != right)
                if switches >= max(3, len(app_focuses) // 2):
                    key = (IrritantKind.CONTEXT_SWITCH, "Repeated application switching")
                    irritant = irritants.setdefault(
                        key,
                        Irritant(
                            kind=IrritantKind.CONTEXT_SWITCH,
                            title="Repeated application switching",
                            description=(
                                "Operators bounce between tools repeatedly, which is a strong "
                                "signal of fragmented execution."
                            ),
                            severity=0.7,
                        ),
                    )
                    irritant.frequency += 1
                    irritant.evidence.append(" -> ".join(app_focuses[:6]))

            repeated_labels = defaultdict(int)
            for step in self._trace_steps(trace):
                repeated_labels[step["label"]] += 1

            for label, frequency in repeated_labels.items():
                if frequency >= 2 and ("Save" in label or "Submit" in label):
                    key = (IrritantKind.REWORK, label)
                    irritant = irritants.setdefault(
                        key,
                        Irritant(
                            kind=IrritantKind.REWORK,
                            title="Repeated structural action",
                            description=(
                                "The same structural action happens multiple times in one session, "
                                "which usually means rework or failed first-time completion."
                            ),
                            severity=0.6,
                            impacted_steps=[label],
                        ),
                    )
                    irritant.frequency += frequency
                    irritant.evidence.append(f"{trace.session_id}: {label} x{frequency}")

            if {"Outlook", "Excel", "erp-connector"} & {event.app for event in events}:
                key = (IrritantKind.MANUAL_TRANSCRIPTION, "Manual cross-tool transcription")
                irritant = irritants.setdefault(
                    key,
                    Irritant(
                        kind=IrritantKind.MANUAL_TRANSCRIPTION,
                        title="Manual cross-tool transcription",
                        description=(
                            "The trace suggests operators move information across tools manually "
                            "instead of flowing it through an integrated data path."
                        ),
                        severity=0.75,
                    ),
                )
                irritant.frequency += 1
                irritant.evidence.append(trace.session_id)

            for current, nxt in zip(events, events[1:]):
                gap = (nxt.timestamp - current.timestamp).total_seconds()
                if current.type == EventType.CUSTOM and current.payload.get("action") == "lookup":
                    key = (IrritantKind.SEARCH, "Repeated lookup and search")
                    irritant = irritants.setdefault(
                        key,
                        Irritant(
                            kind=IrritantKind.SEARCH,
                            title="Repeated lookup and search",
                            description=(
                                "Operators repeatedly search for information instead of retrieving "
                                "it through a stable integrated path."
                            ),
                            severity=0.65,
                        ),
                    )
                    irritant.frequency += 1
                    irritant.evidence.append(f"{trace.session_id}: {current.payload.get('system', current.app)}")

                if gap >= 120:
                    key = (IrritantKind.WAITING, "Long wait between actions")
                    irritant = irritants.setdefault(
                        key,
                        Irritant(
                            kind=IrritantKind.WAITING,
                            title="Long wait between actions",
                            description=(
                                "There is a long pause between consecutive actions, which may "
                                "indicate waiting for data, approval or tool response."
                            ),
                            severity=0.5,
                        ),
                    )
                    irritant.frequency += 1
                    irritant.evidence.append(
                        f"{trace.session_id}: {current.app} -> {nxt.app} ({int(gap)}s)"
                    )

                if (
                    gap >= 300
                    and (
                        current.type == EventType.SUBMIT
                        or current.payload.get("action") == "approval_requested"
                    )
                ):
                    key = (IrritantKind.VALIDATION_BOTTLENECK, "Approval bottleneck")
                    irritant = irritants.setdefault(
                        key,
                        Irritant(
                            kind=IrritantKind.VALIDATION_BOTTLENECK,
                            title="Approval bottleneck",
                            description=(
                                "A submit or approval request is followed by a long idle period, "
                                "which suggests manual approval latency."
                            ),
                            severity=0.72,
                        ),
                    )
                    irritant.frequency += 1
                    irritant.evidence.append(
                        f"{trace.session_id}: {current.app} idle {int(gap)}s after approval request"
                    )

            for event in events:
                for key_name in ("invoice_id", "supplier_code", "document_id", "reference_id", "thread_id"):
                    value = event.payload.get(key_name)
                    if value:
                        reference_to_apps[f"{key_name}:{value}"].add(event.app)

            for reference, apps in reference_to_apps.items():
                if len(apps) >= 2:
                    key = (IrritantKind.DOUBLE_ENTRY, "Same reference across multiple tools")
                    irritant = irritants.setdefault(
                        key,
                        Irritant(
                            kind=IrritantKind.DOUBLE_ENTRY,
                            title="Same reference across multiple tools",
                            description=(
                                "The same business reference appears across several tools, "
                                "which is often a symptom of double entry."
                            ),
                            severity=0.78,
                        ),
                    )
                    irritant.frequency += 1
                    irritant.evidence.append(f"{trace.session_id}: {reference} -> {', '.join(sorted(apps))}")

        ordered = list(irritants.values())
        ordered.sort(key=lambda item: (-item.severity, -item.frequency, item.title))
        return ordered

    def _extract_artifacts(
        self,
        traces: list[SessionTrace],
        procedure: ProcedureDefinition | None,
    ) -> tuple[list[ArtifactIO], list[ArtifactIO]]:
        inputs: dict[tuple[str, ArtifactKind, ArtifactDirection], ArtifactIO] = {}
        outputs: dict[tuple[str, ArtifactKind, ArtifactDirection], ArtifactIO] = {}

        if procedure:
            for artifact in procedure.input_artifacts:
                inputs[(artifact.name, artifact.kind, artifact.direction)] = artifact
            for artifact in procedure.output_artifacts:
                outputs[(artifact.name, artifact.kind, artifact.direction)] = artifact

        for trace in traces:
            for event in trace.events:
                app_lc = event.app.lower()
                if app_lc in _EMAIL_APPS:
                    key = ("Client email", ArtifactKind.EMAIL, ArtifactDirection.INPUT)
                    inputs.setdefault(
                        key,
                        ArtifactIO(
                            name="Client email",
                            kind=ArtifactKind.EMAIL,
                            direction=ArtifactDirection.INPUT,
                            source=event.app,
                            description="Inbound email used as process trigger.",
                        ),
                    )
                if app_lc in _SPREADSHEET_APPS:
                    key = ("Working spreadsheet", ArtifactKind.FILE, ArtifactDirection.INPUT)
                    inputs.setdefault(
                        key,
                        ArtifactIO(
                            name="Working spreadsheet",
                            kind=ArtifactKind.FILE,
                            direction=ArtifactDirection.INPUT,
                            source=event.app,
                            description="Spreadsheet consulted or updated during execution.",
                        ),
                    )
                if app_lc in _PDF_APPS:
                    key = ("Attached PDF", ArtifactKind.PDF, ArtifactDirection.INPUT)
                    inputs.setdefault(
                        key,
                        ArtifactIO(
                            name="Attached PDF",
                            kind=ArtifactKind.PDF,
                            direction=ArtifactDirection.INPUT,
                            source=event.app,
                            description="Document attachment consulted during the process.",
                        ),
                    )
                if app_lc in _ERP_APPS or event.type == EventType.ERP_EVENT:
                    name = "ERP record"
                    if event.payload.get("invoice_id"):
                        name = f"Invoice {event.payload['invoice_id']}"
                    key = (name, ArtifactKind.ERP_RECORD, ArtifactDirection.INPUT)
                    inputs.setdefault(
                        key,
                        ArtifactIO(
                            name=name,
                            kind=ArtifactKind.ERP_RECORD,
                            direction=ArtifactDirection.INPUT,
                            source=event.app,
                            description="Structured ERP record referenced during the process.",
                        ),
                    )

                if event.type == EventType.ANNOTATION:
                    key = ("Operator note", ArtifactKind.MESSAGE, ArtifactDirection.INPUT)
                    note = str(event.payload.get("text", "")).strip()
                    artifact = inputs.setdefault(
                        key,
                        ArtifactIO(
                            name="Operator note",
                            kind=ArtifactKind.MESSAGE,
                            direction=ArtifactDirection.INPUT,
                            source=event.app,
                            description="Explicit note entered by the operator.",
                        ),
                    )
                    if note:
                        artifact.examples = sorted(set([*artifact.examples, note]))

                if event.type == EventType.CUSTOM:
                    action = str(event.payload.get("action", "")).strip().lower()
                    if action in {"email_received", "email_sent"}:
                        direction = (
                            ArtifactDirection.INPUT if action == "email_received" else ArtifactDirection.OUTPUT
                        )
                        collection = inputs if direction == ArtifactDirection.INPUT else outputs
                        key = ("Connector email", ArtifactKind.EMAIL, direction)
                        collection.setdefault(
                            key,
                            ArtifactIO(
                                name="Connector email",
                                kind=ArtifactKind.EMAIL,
                                direction=direction,
                                source=event.app,
                                description="Structured email artifact received through the connector.",
                                examples=[
                                    str(event.payload.get("intent", "") or event.payload.get("thread_id", "")).strip()
                                ] if event.payload.get("intent") or event.payload.get("thread_id") else [],
                            ),
                        )

                    if action in {"document_opened", "document_exported"}:
                        direction = (
                            ArtifactDirection.INPUT if action == "document_opened" else ArtifactDirection.OUTPUT
                        )
                        collection = inputs if direction == ArtifactDirection.INPUT else outputs
                        kind_raw = str(event.payload.get("format", "")).lower()
                        kind = ArtifactKind.PDF if kind_raw == "pdf" else ArtifactKind.FILE
                        name = str(event.payload.get("document_kind", "document")).replace("_", " ")
                        key = (name.title(), kind, direction)
                        collection.setdefault(
                            key,
                            ArtifactIO(
                                name=name.title(),
                                kind=kind,
                                direction=direction,
                                source=event.app,
                                description="Structured document artifact sent by the document connector.",
                            ),
                        )

                if event.type == EventType.SUBMIT:
                    key = ("Submitted request", ArtifactKind.FORM, ArtifactDirection.OUTPUT)
                    outputs.setdefault(
                        key,
                        ArtifactIO(
                            name="Submitted request",
                            kind=ArtifactKind.FORM,
                            direction=ArtifactDirection.OUTPUT,
                            source=event.app,
                            description="Form or transaction committed to the target system.",
                        ),
                    )
                if event.type == EventType.EXPORT:
                    key = ("Exported file", ArtifactKind.FILE, ArtifactDirection.OUTPUT)
                    outputs.setdefault(
                        key,
                        ArtifactIO(
                            name="Exported file",
                            kind=ArtifactKind.FILE,
                            direction=ArtifactDirection.OUTPUT,
                            source=event.app,
                            description="File produced for downstream use.",
                        ),
                    )
                if event.type == EventType.PRINT:
                    key = ("Printed document", ArtifactKind.PAPER, ArtifactDirection.OUTPUT)
                    outputs.setdefault(
                        key,
                        ArtifactIO(
                            name="Printed document",
                            kind=ArtifactKind.PAPER,
                            direction=ArtifactDirection.OUTPUT,
                            source=event.app,
                            description="Paper output produced by the process.",
                        ),
                    )

        return list(inputs.values()), list(outputs.values())

    def _collect_business_rules(
        self,
        procedure: ProcedureDefinition | None,
        decisions: list[DecisionPoint],
    ) -> list[BusinessRule]:
        rules: dict[tuple[str, str], BusinessRule] = {}

        if procedure:
            for rule in procedure.decision_rules:
                rules[(rule.condition, rule.outcome)] = rule

        for decision in decisions:
            for rule in decision.rules:
                rules.setdefault((rule.condition, rule.outcome), rule)

        return list(rules.values())

    def _coverage_score(
        self,
        observed_steps: list[ObservedStep],
        procedure: ProcedureDefinition | None,
    ) -> float:
        if not procedure or not procedure.steps:
            return 0.0

        observed_labels = [step.label.lower() for step in observed_steps]
        matched = 0
        for declared in procedure.steps:
            label = declared.label.lower()
            if any(label in observed or observed in label for observed in observed_labels):
                matched += 1
        return round(matched / len(procedure.steps), 4)

    def _divergence_score(
        self,
        observed_steps: list[ObservedStep],
        procedure: ProcedureDefinition | None,
        irritants: list[Irritant],
    ) -> float:
        if not procedure or not procedure.steps:
            base = 0.85 if observed_steps else 0.0
        else:
            declared_labels = {step.label.lower() for step in procedure.steps}
            observed_labels = {step.label.lower() for step in observed_steps}
            unexpected = len([label for label in observed_labels if label not in declared_labels])
            missing = len([label for label in declared_labels if label not in observed_labels])
            total = max(len(declared_labels) + len(observed_labels), 1)
            base = (unexpected + missing) / total

        if irritants:
            irritant_pressure = mean(irritant.severity for irritant in irritants[:3]) * 0.25
            base = min(1.0, base + irritant_pressure)
        return round(base, 4)

    def _build_summary(
        self,
        *,
        observed_steps: list[ObservedStep],
        decisions: list[DecisionPoint],
        irritants: list[Irritant],
        procedure: ProcedureDefinition | None,
    ) -> str:
        top_steps = ", ".join(step.label for step in observed_steps[:4]) or "no stable steps yet"
        decision_count = len(decisions)
        irritant_count = len(irritants)
        if procedure and procedure.name:
            prefix = f"Compared with declared procedure '{procedure.name}', "
        else:
            prefix = "Without a declared baseline, "
        return (
            f"{prefix}Jean-Marc reconstructed the live workflow around {top_steps}. "
            f"It found {decision_count} decision point(s) and {irritant_count} recurring irritant(s)."
        )

    def _build_recommendations(
        self,
        *,
        procedure: ProcedureDefinition | None,
        irritants: list[Irritant],
        coverage_score: float,
        divergence_score: float,
    ) -> list[ProcessRecommendation]:
        recommendations: dict[str, ProcessRecommendation] = {}

        if not procedure or not procedure.steps:
            recommendations["declared-baseline"] = ProcessRecommendation(
                title="Register a declared baseline",
                description="Document the official process so the observed reality can be compared step by step.",
                rationale="Coverage stays weak without a declared baseline.",
                automation_potential=0.4,
            )
        elif coverage_score < 0.75:
            recommendations["refine-baseline"] = ProcessRecommendation(
                title="Refine the declared procedure",
                description="Some declared steps do not match reality. Review the baseline with field operators.",
                rationale=f"Coverage score is {coverage_score:.2f}.",
                automation_potential=0.35,
            )

        for irritant in irritants:
            if irritant.kind in {IrritantKind.MANUAL_TRANSCRIPTION, IrritantKind.DOUBLE_ENTRY}:
                recommendations["integration"] = ProcessRecommendation(
                    title="Automate cross-tool data flow",
                    description="Replace manual copy-paste and double entry with a connector or workflow hand-off.",
                    rationale=irritant.description,
                    automation_potential=0.9,
                    impacted_steps=irritant.impacted_steps,
                    related_irritants=[irritant.title],
                )
            elif irritant.kind == IrritantKind.SEARCH:
                recommendations["lookup"] = ProcessRecommendation(
                    title="Centralize lookup data",
                    description="Provide one trusted lookup surface instead of repeated searches across tools.",
                    rationale=irritant.description,
                    automation_potential=0.7,
                    related_irritants=[irritant.title],
                )
            elif irritant.kind in {IrritantKind.WAITING, IrritantKind.VALIDATION_BOTTLENECK}:
                recommendations["approval"] = ProcessRecommendation(
                    title="Shorten approval latency",
                    description="Introduce approval SLA tracking or policy-based auto-approval for low-risk cases.",
                    rationale=irritant.description,
                    automation_potential=0.82,
                    related_irritants=[irritant.title],
                )

        if divergence_score >= 0.8:
            recommendations["process-review"] = ProcessRecommendation(
                title="Run a formal process review",
                description="The real workflow differs strongly from the declared one. Run a workshop with operations and process owners.",
                rationale=f"Divergence score is {divergence_score:.2f}.",
                automation_potential=0.25,
            )

        return list(recommendations.values())
