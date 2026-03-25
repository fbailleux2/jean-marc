# Jean-Marc

**Jean-Marc is a field process intelligence platform.**

It starts from the same observation DNA as Jean, but goes further: it compares
declared procedures with real traces, reconstructs micro-steps, extracts hidden
decisions, identifies irritants, inventories inputs and outputs, and sends a
machine-readable process snapshot into the validation and corpus pipeline.

Jean-Marc is designed for process discovery, operational continuous improvement
and AI-readiness. It is not a surveillance tool.

## What Jean-Marc adds on top of Jean

- Declared procedure registration via API
- Reconstructed process analysis per `process_context`
- Aggregated observed steps with frequency and average duration
- Inferred decision points and business rules
- Irritant detection for context switching, rework, waiting, lookup churn, approval bottlenecks and manual transcription
- Input/output artifact extraction
- Rich connectors for ERP, annotations, email, documents, lookups and approvals
- Provider-aware Gmail and Outlook message connectors
- Mermaid, BPMN and Markdown exports of reconstructed process maps
- Privacy and retention endpoints for workstation export, erase and purge
- Aggregator analytics dashboard for portfolio-level process monitoring
- Validator enrichment workflow before approval
- Machine-readable corpus bundle on approval

## Architecture

| Component | Role |
|-----------|------|
| `jean-marc-agent` | Local capture, offline-first buffering, event emission |
| `jean-marc-aggregator` | Ingests events, stores traces, detects patterns, reconstructs the real process |
| `jean-marc-validator` | Human review, enrichment, approval and rejection |
| `jean-marc-corpus-feeder` | Submits validated observations to KFabric |
| `jean-marc-bridges/flowfabric` | Optional bridge for FlowFabric human-gate integration |

## Core flow

```text
Workstation / source systems
  -> jean-marc-agent or connector
  -> jean-marc-aggregator /ingest
     -> anonymization
     -> trace persistence
     -> pattern detection
     -> process reconstruction
     -> rich observation generation
  -> jean-marc-validator
     -> enrich / approve / reject
  -> KFabric
```

## Machine-readable process model

Jean-Marc stores and exchanges the following structured objects:

- `BusinessEvent`
- `SessionTrace`
- `PatternHypothesis`
- `ProcedureDefinition`
- `ObservedStep`
- `DecisionPoint`
- `Irritant`
- `ArtifactIO`
- `ProcessAnalysis`
- `FieldObservation`

## Quick start

```bash
git clone https://github.com/fbailleux2/jean-marc.git
cd jean-marc
pip install uv
uv sync --extra dev
uv run python -m pytest tests -q
```

To run locally:

```bash
uv run jean-marc-aggregator
uv run jean-marc-validator
uv run jean-marc-agent
```

To run the agent smoke test:

```bash
uv run python scripts/smoke_test_agent.py --dry-run
```

## Key API endpoints

### Aggregator

- `POST /ingest`
- `GET /patterns`
- `POST /procedures/register`
- `GET /procedures`
- `GET /procedures/{process_context}`
- `GET /analysis/{process_context}`
- `GET /analysis/{process_context}/recommendations`
- `GET /analysis/{process_context}/mermaid`
- `GET /analysis/{process_context}/bpmn`
- `GET /analysis/{process_context}/report`
- `GET /analytics/overview`
- `GET /analytics/processes`
- `GET /privacy/workstations/{workstation_id}/export`
- `DELETE /privacy/workstations/{workstation_id}`
- `POST /retention/purge`
- `POST /connectors/erp/events`
- `POST /connectors/annotations`
- `POST /connectors/email/events`
- `POST /connectors/gmail/messages`
- `POST /connectors/outlook/messages`
- `POST /connectors/documents/events`
- `POST /connectors/lookups/events`
- `POST /connectors/approvals/events`
- `GET /connectors/providers/gmail/oauth/start`
- `GET /connectors/providers/gmail/oauth/callback`
- `POST /connectors/providers/gmail/webhooks`
- `POST /connectors/providers/gmail/watch/renew`
- `GET /connectors/providers/outlook/oauth/start`
- `GET /connectors/providers/outlook/callback`
- `POST /connectors/providers/outlook/notifications`
- `POST /connectors/providers/outlook/lifecycle`
- `POST /connectors/providers/outlook/subscriptions/renew`
- `GET /connectors/providers/connections`
- `DELETE /connectors/providers/connections/{connection_id}`
- `GET /ui/`

### Validator

- `GET /observations`
- `POST /observations/register`
- `POST /observations/{id}/enrich`
- `POST /observations/{id}/approve`
- `POST /observations/{id}/reject`
- `POST /webhook/flowfabric`
- `GET /ui/`

## Example: register a declared procedure

```bash
curl -X POST http://localhost:8100/procedures/register \
  -H "Content-Type: application/json" \
  -d '{
    "process_context": "invoice-exception",
    "name": "Invoice exception handling",
    "declared_procedure": "Open the email, qualify the exception, submit the ERP correction.",
    "steps": [
      {"position": 1, "label": "Open Outlook"},
      {"position": 2, "label": "Save data in Excel"},
      {"position": 3, "label": "Submit in SAP"}
    ]
  }'
```

## Example: ingest an operator annotation

```bash
curl -X POST http://localhost:8100/connectors/annotations \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "sess-42",
    "process_context": "invoice-exception",
    "app": "FlowFabric-Inbox",
    "text": "Si le client est VIP, je passe devant.",
    "tags": ["priority", "field-rule"]
  }'
```

## Example: inspect the reconstructed process

```bash
curl http://localhost:8100/analysis/invoice-exception | python -m json.tool
```

The analysis contains:

- observed steps
- decisions
- irritants
- input artifacts
- output artifacts
- business rules
- recommendations
- Mermaid process map export
- BPMN process map export
- coverage and divergence scores

## Example: export a process map and report

```bash
curl http://localhost:8100/analysis/invoice-exception/mermaid
curl http://localhost:8100/analysis/invoice-exception/bpmn
curl http://localhost:8100/analysis/invoice-exception/report
```

## Example: provider-aware Gmail / Outlook ingestion

```bash
curl -X POST http://localhost:8100/connectors/gmail/messages \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "sess-mail-1",
    "process_context": "customer-quote",
    "message_id": "gmail-001",
    "thread_id": "thread-001",
    "mailbox": "sales@example.com",
    "subject": "Customer quote request",
    "labels": ["INBOX"],
    "reference_id": "Q-101"
  }'

curl -X POST http://localhost:8100/connectors/outlook/messages \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "sess-mail-1",
    "process_context": "customer-quote",
    "internet_message_id": "<outlook-001@example.com>",
    "conversation_id": "conv-001",
    "mailbox": "sales@example.com",
    "subject": "Re: Customer quote request",
    "folder": "Sent Items",
    "reference_id": "Q-101"
  }'
```

## Example: real Gmail / Outlook OAuth activation

Start the browser-based OAuth flow:

```bash
open "http://localhost:8100/connectors/providers/gmail/oauth/start?process_context=customer-quote&workstation_id=ws-gmail"
open "http://localhost:8100/connectors/providers/outlook/oauth/start?process_context=customer-quote&workstation_id=ws-outlook"
```

After callback completion, inspect registered provider connections:

```bash
curl http://localhost:8100/connectors/providers/connections | python -m json.tool
```

Generate the exact values to paste into Google Cloud and Azure for your current environment:

```bash
uv run python scripts/print_provider_setup.py
uv run python scripts/print_provider_setup.py --public-base-url https://your-public-host.example.com
```

Provider webhooks:

- Gmail Pub/Sub push target: `POST /connectors/providers/gmail/webhooks`
- Outlook Graph notifications: `POST /connectors/providers/outlook/notifications`
- Outlook lifecycle notifications: `POST /connectors/providers/outlook/lifecycle`

## Example: dashboard and analytics

```bash
open http://localhost:8100/ui/
curl http://localhost:8100/analytics/overview | python -m json.tool
curl http://localhost:8100/analytics/processes | python -m json.tool
```

## Example: privacy export and retention purge

```bash
curl http://localhost:8100/privacy/workstations/ws-001/export

curl -X DELETE http://localhost:8100/privacy/workstations/ws-001

curl -X POST http://localhost:8100/retention/purge \
  -H "Content-Type: application/json" \
  -d '{"before": "2026-01-01T00:00:00Z"}'
```

## Example: enrich an observation before approval

```bash
curl -X POST http://localhost:8200/observations/<id>/enrich \
  -H "Content-Type: application/json" \
  -d '{
    "examples": ["Client email -> Excel -> SAP"],
    "business_rules": [
      {"condition": "VIP customer", "outcome": "Prioritize the case", "source": "analyst"}
    ],
    "metadata": {"analyst_note": "Validated with operations lead"}
  }'
```

## Environment

See [.env.example](./.env.example). The main variables are:

- `JEAN_AGGREGATOR_URL`
- `JEAN_STORE`
- `JEAN_PG_DSN`
- `JEAN_PROCESS_CONTEXT`
- `JEAN_WORKSTATION_ID`
- `JEAN_BUFFER_PATH`
- `JEAN_API_KEY`
- `JEAN_VALIDATOR_URL`
- `JEAN_OBS_THRESHOLD`
- `JEAN_OBS_STORE_PATH`
- `JEAN_FLOWFABRIC_WEBHOOK`
- `JEAN_KFABRIC_URL`
- `JEAN_KFABRIC_API_KEY`
- `JEAN_PROVIDER_STORE_PATH`
- `JEAN_CONNECTOR_STATE_SECRET`
- `JEAN_PUBLIC_BASE_URL`
- `JEAN_GMAIL_CLIENT_ID`
- `JEAN_GMAIL_CLIENT_SECRET`
- `JEAN_GMAIL_REDIRECT_URI`
- `JEAN_GMAIL_PUBSUB_TOPIC`
- `JEAN_GMAIL_SCOPES`
- `JEAN_GMAIL_WATCH_LABEL_IDS`
- `JEAN_GMAIL_WATCH_LABEL_FILTER_BEHAVIOR`
- `JEAN_OUTLOOK_CLIENT_ID`
- `JEAN_OUTLOOK_CLIENT_SECRET`
- `JEAN_OUTLOOK_TENANT_ID`
- `JEAN_OUTLOOK_REDIRECT_URI`
- `JEAN_OUTLOOK_NOTIFICATION_URL`
- `JEAN_OUTLOOK_LIFECYCLE_URL`
- `JEAN_OUTLOOK_SCOPES`

The normalized Gmail and Outlook connector routes can ingest already-prepared payloads on:

- `/connectors/gmail/messages`
- `/connectors/outlook/messages`

The real OAuth integrations do require the provider OAuth env vars above, and they store refresh tokens and subscription state in the provider store path.
Use a protected filesystem path or secret store in production.

## Tests

Current validation baseline:

```bash
uv run python -m pytest tests -q
```

At the time this project was generated, the suite was green with:

- `181 passed`
- `1 skipped`

## Repository

- GitHub: [fbailleux2/jean-marc](https://github.com/fbailleux2/jean-marc)
