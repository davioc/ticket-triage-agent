# ticket-triage-agent

The ticket-side companion to [incident-triage-engine](https://github.com/davioc/incident-triage-engine):
that service turns log bursts into incident reports; this one turns tracker
deliveries into severity verdicts with a recommended action attached.

A tracker (GitHub issues today, Linear alongside) delivers a webhook. The agent
verifies it, normalizes it into one event shape, classifies severity (through a
deterministic mock or a local model over Ollama) and answers with a report that
says what a human should do next. The code-change check and its fix proposal
ship now: when a recent commit in the ticket's repo explains the ticket, the
report names the suspect change and sketches the fix. `POST /api/v1/fix-pr`
delivers it: the route reverts the suspect commit on a fix branch and opens a
**draft** PR, refusing with a reason when the revert cannot be placed cleanly.

## Provenance

The webhook verification order, the per-source signature table, the delivery
ledger and the mock/model classifier split are adapted from
`incident-triage-engine` (`src/webhooks.py`, `src/api/webhooks.py`,
`src/llm_client.py`), copied self-contained rather than shared as a package so
the two services stay independently deployable and independently readable.

## The verification order

Every delivery passes the same gates, in this order, and each refusal names its
reason in the body:

1. **Source configured?** 503 naming the source. An endpoint that cannot verify
   a delivery is not a webhook endpoint.
2. **Body inside the ceiling?** 413 before any parsing.
3. **Signature matches the raw bytes?** 403 before any parsing.
4. **Payload readable?** 400 naming what was unreadable.
5. **Worth triaging?** 200 with a reason, because senders retry 4xx and would
   turn one ping into a dozen requests.
6. **Delivery id seen before?** 200 with `duplicate`, no classification call.

## Quickstart

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$env:AGENT_LINEAR_WEBHOOK_SECRET = "dev-secret"
.venv\Scripts\python -m uvicorn src.agent.main:app --host 127.0.0.1 --port 8003
```

Then read the contract without a secret, or send a signed delivery:

```powershell
Invoke-RestMethod http://127.0.0.1:8003/api/v1/webhooks
```

Set `AGENT_MODE=ollama` (and `AGENT_OLLAMA_MODEL`, `AGENT_OLLAMA_BASE_URL` as
needed) to route verdicts through a local model server instead of the keyword
tiers. Set `AGENT_GITHUB_TOKEN` to let the code-change check read recent commits
for the repos tickets name and `POST /api/v1/fix-pr` open draft PRs; without one
the check stays silent and fix PRs cannot be opened. Set
`AGENT_AFTERACTION_URL` (and `AGENT_AFTERACTION_TOP_K` as needed) to let fix
proposals cite after-action-rca postmortems for the ticket's own words; without
one the proposals go out uncited.

## Layout

| Path | What lives there |
| --- | --- |
| `src/agent/config.py` | environment-backed settings, `AGENT_` prefixed |
| `src/agent/schema.py` | `TicketEvent` in, `TicketReport` out |
| `src/agent/webhooks.py` | verification helpers, normalizers, ledger and event store |
| `src/agent/classifier.py` | mock tiers and the Ollama verdict path |
| `src/agent/codecheck.py` | recent-commit correlation and the fix sketch |
| `src/agent/fixpr.py` | patch inversion and the draft-PR opening |
| `src/agent/search_client.py` | read-only `/search` retrieval for citations |
| `src/agent/pipeline.py` | event to report, severity to recommended action |
| `src/agent/main.py` | the FastAPI surface |

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

The suite is fully mocked: no network, no model server, under a second.