"""The contract between a tracker delivery and the verdict the agent returns.

``TicketEvent`` is what every accepted source normalizes into, and
``TicketReport`` is what the pipeline answers with. The sources may disagree
about field names and event shapes; nothing downstream of ``TicketEvent`` is
allowed to know that. ``CodeChange`` and ``FixProposal`` ride along on the
report when the code-change check finds a suspect and sketches a fix.
"""

from datetime import datetime, timezone
from typing import List, Optional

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
    # The repo the ticket names, as ``owner/name``; empty when the source does
    # not carry one. The code-change check reads recent changes from it.
    repo: str = ""
    received_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class CodeChange(BaseModel):
    """One recent change in the ticket's repo that the check considered.

    ``score`` is how much of the ticket's own words the change message carries,
    weighted by recency; ``evidence`` names the words they share, so a reader
    can judge the correlation instead of trusting the number.
    """

    sha: str
    title: str
    author: str = ""
    committed_at: str = ""
    changed_paths: List[str] = Field(default_factory=list)
    score: float = 0.0
    evidence: List[str] = Field(default_factory=list)


class PostmortemCitation(BaseModel):
    """One after-action-rca hit a fix proposal cites as prior art.

    The fields are the citation parts a reviewer needs: which stored document
    matched, its title, how strongly, and the excerpt the match came from.
    """

    file_path: str
    title: str = ""
    score: float = 0.0
    excerpt: str = ""


class FixProposal(BaseModel):
    """The fix the agent would propose if a human accepted the correlation.

    A sketch, not a patch: the branch it would use, the files the suspect
    change touched, and the outline a pull request would follow.
    """

    branch: str
    files: List[str] = Field(default_factory=list)
    patch_outline: List[str] = Field(default_factory=list)
    rationale: str = ""
    # Empty unless the agent was pointed at an after-action-rca instance.
    citations: List[PostmortemCitation] = Field(default_factory=list)


class TicketReport(BaseModel):
    """The agent's verdict on one event: severity, why, and what to do next."""

    ticket_id: str
    severity: str
    rationale: str
    recommended_action: str
    triage_mode: str
    code_change: Optional[CodeChange] = None
    fix_proposal: Optional[FixProposal] = None
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
