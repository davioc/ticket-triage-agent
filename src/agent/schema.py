"""The contract between a tracker delivery and the verdict the agent returns.

Two models carry the whole flow: ``TicketEvent`` is what every accepted source
normalizes into, and ``TicketReport`` is what the pipeline answers with. The
sources may disagree about field names and event shapes; nothing downstream of
``TicketEvent`` is allowed to know that.
"""

from datetime import datetime, timezone
from typing import List

from pydantic import BaseModel, Field


class TicketEvent(BaseModel):
    """One tracker delivery, normalized across sources."""

    source: str
    event_type: str
    ticket_id: str
    title: str
    body: str = ""
    labels: List[str] = Field(default_factory=list)
    delivery_id: str = ""
    received_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class TicketReport(BaseModel):
    """The agent's verdict on one event: severity, why, and what to do next."""

    ticket_id: str
    severity: str
    rationale: str
    recommended_action: str
    triage_mode: str
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
