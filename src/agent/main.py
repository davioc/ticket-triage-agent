"""The HTTP surface: health, the webhook contract, and the ingest endpoint.

The ingest endpoint follows the verification order stated in webhooks.py, step
for step; the response bodies name the reason for every refusal so a sender
( and a reader of the access log) can tell a policy answer from a bug.
"""

import logging
from typing import Any, Dict, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.agent import __version__
from src.agent import fixpr
from src.agent import search_client
from src.agent.classifier import ClassifierError
from src.agent.codecheck import GitHubChangesClient
from src.agent.config import AgentSettings
from src.agent.pipeline import triage
from src.agent.webhooks import (
    GITHUB_DELIVERY_HEADER,
    GITHUB_EVENT_HEADER,
    GITHUB_SIGNATURE_HEADER,
    LINEAR_DELIVERY_HEADER,
    LINEAR_EVENT_HEADER,
    LINEAR_SIGNATURE_HEADER,
    NORMALIZERS,
    SIGNATURE_PREFIXES,
    WebhookRejected,
    delivery_ledger,
    event_store,
    is_actionable,
    parse_body,
    verify_signature,
)

logger = logging.getLogger("ticket-triage-agent.webhooks")

# The per-source header names. The signature scheme differs, but only in the
# header and the prefix; everything downstream of the table is shared.
SOURCE_SPECS: Dict[str, Dict[str, Any]] = {
    "github": {
        "event_header": GITHUB_EVENT_HEADER,
        "signature_header": GITHUB_SIGNATURE_HEADER,
        "delivery_header": GITHUB_DELIVERY_HEADER,
    },
    "linear": {
        "event_header": LINEAR_EVENT_HEADER,
        "signature_header": LINEAR_SIGNATURE_HEADER,
        "delivery_header": LINEAR_DELIVERY_HEADER,
    },
}


def create_app(
    agent_settings: Optional[AgentSettings] = None,
    pr_client: Optional[fixpr.PullRequestClient] = None,
) -> FastAPI:
    """Build the app; tests inject settings, production reads the environment."""
    settings = agent_settings if agent_settings is not None else AgentSettings()

    def secret_for(source: str) -> str:
        return {
            "github": settings.github_webhook_secret,
            "linear": settings.linear_webhook_secret,
        }.get(source, "")

    app = FastAPI(title="Ticket Triage Agent", version=__version__)

    # The code-change check reads GitHub only when a token is configured;
    # without one the report stays silent about causes rather than failing.
    changes_client = (
        GitHubChangesClient(settings.github_token) if settings.github_token else None
    )
    # The fix-PR route opens draft PRs through the same token; tests inject a
    # fake client so no route ever reaches the network.
    fixpr_client = pr_client
    if fixpr_client is None and settings.github_token:
        fixpr_client = fixpr.GitHubPullRequestClient(settings.github_token)
    # Postmortem citations read after-action-rca only when a base URL is
    # configured; without one the proposals go out uncited rather than failing.
    search = (
        search_client.HttpSearchClient(settings.afteraction_url)
        if settings.afteraction_url
        else None
    )

    @app.exception_handler(WebhookRejected)
    async def rejected(request: Request, exc: WebhookRejected) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"reason": exc.reason})

    @app.get("/api/v1/health", summary="Liveness")
    async def health() -> Dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/ready", summary="Readiness: mode and configured sources")
    async def ready() -> Dict[str, Any]:
        return {
            "status": "ok",
            "mode": settings.mode,
            "codecheck": bool(settings.github_token),
            "postmortem_citations": bool(settings.afteraction_url),
            "sources": sorted(
                secret_for(s) and s for s in SOURCE_SPECS if secret_for(s)
            ),
        }

    @app.get(
        "/api/v1/webhooks", summary="The ingestion contract, readable without a secret"
    )
    async def webhook_contract() -> Dict[str, Any]:
        return {
            "max_body_bytes": settings.max_body_bytes,
            "signature_prefixes": SIGNATURE_PREFIXES,
            "sources": {
                name: {**spec, "secret_configured": bool(secret_for(name))}
                for name, spec in SOURCE_SPECS.items()
            },
        }

    @app.post("/api/v1/webhooks/{source}", summary="Ingest one tracker delivery")
    async def ingest(source: str, request: Request) -> JSONResponse:
        # 1. Source known and configured; an unverifiable endpoint is not a webhook.
        if source not in SOURCE_SPECS:
            return JSONResponse(
                status_code=503,
                content={"reason": f"unknown webhook source {source!r}"},
            )
        secret = secret_for(source)
        if not secret:
            return JSONResponse(
                status_code=503,
                content={
                    "reason": f"source {source!r} has no signing secret configured"
                },
            )
        spec = SOURCE_SPECS[source]

        # 2. Size ceiling, before parsing: a body over the ceiling is refused
        #    whatever it contains.
        raw = await request.body()
        if len(raw) > settings.max_body_bytes:
            return JSONResponse(
                status_code=413,
                content={
                    "reason": (
                        f"body of {len(raw)} bytes exceeds the "
                        f"{settings.max_body_bytes} byte ceiling"
                    )
                },
            )

        # 3. Signature over the raw bytes, before parsing.
        signature = request.headers.get(spec["signature_header"])
        if not verify_signature(secret, raw, signature, source):
            return JSONResponse(
                status_code=403, content={"reason": "signature does not match the body"}
            )

        # 4. Readable JSON.
        payload = parse_body(raw)

        # 5. Worth triaging? A 2xx with a reason, because senders retry 4xx.
        delivery_id = request.headers.get(spec["delivery_header"], "")
        event = NORMALIZERS[source](payload, delivery_id)
        if not is_actionable(event):
            return JSONResponse(
                status_code=200,
                content={
                    "source": source,
                    "event_type": event.event_type,
                    "ingested": False,
                    "reason": "event is not worth triaging",
                },
            )

        # 6. Replay of a delivery id already handled: acknowledged, not redone.
        ledger = delivery_ledger()
        if ledger.seen(delivery_id):
            return JSONResponse(
                status_code=200,
                content={
                    "source": source,
                    "event_type": event.event_type,
                    "ticket_id": event.ticket_id,
                    "ingested": False,
                    "duplicate": True,
                },
            )

        # 7. Classify and answer. A model that cannot answer is a 502, not a crash.
        try:
            report = triage(event, settings, changes_client, search)
        except ClassifierError as exc:
            logger.warning("classification failed for %s: %s", event.ticket_id, exc)
            return JSONResponse(status_code=502, content={"reason": str(exc)})
        logger.info("triaged %s as %s", event.ticket_id, report.severity)
        # Remember the pair: the fix-PR route points at tickets by id later.
        event_store().record(event, report)
        return JSONResponse(
            status_code=200,
            content={
                "source": source,
                "event_type": event.event_type,
                "ticket_id": event.ticket_id,
                "ingested": True,
                "report": report.model_dump(),
            },
        )

    @app.post("/api/v1/fix-pr", summary="Open a draft revert PR for a triaged ticket")
    async def open_fix_pr(payload: Dict[str, Any]) -> JSONResponse:
        # The route is explicit on purpose: nothing opens a PR by itself, so a
        # human has to point at a ticket and ask for the proposal to land.
        ticket_id = str(payload.get("ticket_id") or "")
        if not ticket_id:
            return JSONResponse(
                status_code=400, content={"reason": "ticket_id is required"}
            )
        entry = event_store().get(ticket_id)
        if entry is None:
            return JSONResponse(
                status_code=404,
                content={
                    "reason": (
                        f"no triaged ticket {ticket_id!r} on file; "
                        "ingest a delivery first"
                    )
                },
            )
        event, report = entry
        if report.code_change is None or report.fix_proposal is None:
            return JSONResponse(
                status_code=409,
                content={
                    "reason": (f"ticket {ticket_id!r} has no correlated change on file")
                },
            )
        if fixpr_client is None:
            return JSONResponse(
                status_code=503,
                content={
                    "reason": "no GitHub token configured; fix PRs cannot be opened"
                },
            )
        try:
            result = fixpr.open_fix_pr(
                event, report.code_change, report.fix_proposal, fixpr_client
            )
        except fixpr.InversionError as exc:
            logger.warning("revert refused for %s: %s", ticket_id, exc.reason)
            return JSONResponse(status_code=422, content={"reason": exc.reason})
        except fixpr.FixPrRefused as exc:
            logger.warning("fix PR refused for %s: %s", ticket_id, exc.reason)
            return JSONResponse(status_code=409, content={"reason": exc.reason})
        logger.info("opened draft fix PR for %s on %s", ticket_id, result["branch"])
        return JSONResponse(status_code=200, content={"ticket_id": ticket_id, **result})

    return app


app = create_app()
