"""The pipeline: one normalized event in, one report out.

Kept deliberately thin so the webhook routes stay about HTTP policy and the
classifier stays about verdicts. The code-change check slots in between: when a
change client is wired and a recent commit explains the ticket, the report
carries the suspect change and a sketch of its fix.
"""

from typing import List, Optional

from src.agent import __version__
from src.agent import codecheck
from src.agent import search_client
from src.agent.classifier import classify
from src.agent.config import AgentSettings
from src.agent.schema import FixProposal, PostmortemCitation, TicketEvent, TicketReport

# What each severity means for a human reading the queue. The mapping is the
# product: a severity with no action attached is a number, not a triage.
RECOMMENDED_ACTIONS = {
    "critical": "page the on-call engineer and open an incident now",
    "high": "assign an engineer today",
    "medium": "queue for this sprint",
    "low": "file to the backlog",
    "informational": "no action; keep for the record",
}


def _citations(
    event: TicketEvent,
    settings: AgentSettings,
    proposal: Optional[FixProposal],
    search: Optional[search_client.SearchClient],
) -> List[PostmortemCitation]:
    """Top-k stored postmortems for the ticket's own words, or nothing.

    Retrieval is optional on every axis: no URL, no client, no proposal, or a
    service that cannot answer all leave the proposal uncited, because a
    triage must never be weakened by a retrieval outage.
    """
    if proposal is None or search is None or not settings.afteraction_url:
        return []
    query = f"{event.title}\n{event.body}".strip()[:1_000]
    try:
        hits = search.search(query, settings.afteraction_top_k)
    except search_client.SearchError:
        return []
    return [
        PostmortemCitation(
            file_path=hit.file_path,
            title=hit.title,
            score=hit.score,
            excerpt=hit.excerpt,
        )
        for hit in hits[: settings.afteraction_top_k]
    ]


def triage(
    event: TicketEvent,
    settings: AgentSettings,
    changes_client: Optional[codecheck.ChangesClient] = None,
    search: Optional[search_client.SearchClient] = None,
) -> TicketReport:
    """Classify one event and attach the action its severity implies.

    When a change client is wired, the code-change check runs alongside: the
    report may name a suspect commit and sketch its fix, but the verdict never
    depends on it — a check that finds nothing must not weaken the triage.
    When a search client is wired and a URL configured, the proposal also
    carries postmortem citations; an outage leaves them out, not the verdict.
    """
    severity, rationale = classify(event, settings)
    change = codecheck.check(event, settings, changes_client)
    proposal = (
        codecheck.build_fix_proposal(event, change) if change is not None else None
    )
    citations = _citations(event, settings, proposal, search)
    if proposal is not None and citations:
        proposal.citations = citations
    return TicketReport(
        ticket_id=event.ticket_id,
        severity=severity,
        rationale=rationale,
        recommended_action=RECOMMENDED_ACTIONS.get(severity, "review by hand"),
        triage_mode=f"{settings.mode} (agent {__version__})",
        code_change=change,
        fix_proposal=proposal,
    )
