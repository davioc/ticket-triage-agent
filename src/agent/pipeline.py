"""The pipeline: one normalized event in, one report out.

Kept deliberately thin so the webhook routes stay about HTTP policy and the
classifier stays about verdicts. The code-change check slots in between: when a
change client is wired and a recent commit explains the ticket, the report
carries the suspect change and a sketch of its fix.
"""

from typing import Optional

from src.agent import __version__
from src.agent import codecheck
from src.agent.classifier import classify
from src.agent.config import AgentSettings
from src.agent.schema import TicketEvent, TicketReport

# What each severity means for a human reading the queue. The mapping is the
# product: a severity with no action attached is a number, not a triage.
RECOMMENDED_ACTIONS = {
    "critical": "page the on-call engineer and open an incident now",
    "high": "assign an engineer today",
    "medium": "queue for this sprint",
    "low": "file to the backlog",
    "informational": "no action; keep for the record",
}


def triage(
    event: TicketEvent,
    settings: AgentSettings,
    changes_client: Optional[codecheck.ChangesClient] = None,
) -> TicketReport:
    """Classify one event and attach the action its severity implies.

    When a change client is wired, the code-change check runs alongside: the
    report may name a suspect commit and sketch its fix, but the verdict never
    depends on it — a check that finds nothing must not weaken the triage.
    """
    severity, rationale = classify(event, settings)
    change = codecheck.check(event, settings, changes_client)
    proposal = (
        codecheck.build_fix_proposal(event, change) if change is not None else None
    )
    return TicketReport(
        ticket_id=event.ticket_id,
        severity=severity,
        rationale=rationale,
        recommended_action=RECOMMENDED_ACTIONS.get(severity, "review by hand"),
        triage_mode=f"{settings.mode} (agent {__version__})",
        code_change=change,
        fix_proposal=proposal,
    )
