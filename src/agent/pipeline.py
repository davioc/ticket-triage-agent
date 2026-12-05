"""The pipeline: one normalized event in, one report out.

Kept deliberately thin so the webhook routes stay about HTTP policy and the
classifier stays about verdicts; the pipeline is the place a future
code-change check and fix proposal will slot in without disturbing either.
"""

from src.agent import __version__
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


def triage(event: TicketEvent, settings: AgentSettings) -> TicketReport:
    """Classify one event and attach the action its severity implies."""
    severity, rationale = classify(event, settings)
    return TicketReport(
        ticket_id=event.ticket_id,
        severity=severity,
        rationale=rationale,
        recommended_action=RECOMMENDED_ACTIONS.get(severity, "review by hand"),
        triage_mode=f"{settings.mode} (agent {__version__})",
    )
