"""The code-change check: which recent change in the repo explains the ticket.

The check is deliberately narrow. It reads recent commits for the repo the
ticket names, scores each one by how much of the ticket's own words the change
message carries, weighted by recency, and answers with the best correlation and
its evidence — or with nothing at all, because a triage that guesses at a cause
is worse than one that says none is known.

The GitHub client is injectable so the suite stays fully mocked: tests swap in
a fake that returns canned commit lists and never touch the network.
"""

import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Protocol, Tuple

import httpx

from src.agent.config import AgentSettings
from src.agent.schema import CodeChange, FixProposal, TicketEvent

# Correlation floor. A change has to carry a third of the ticket's words to be
# worth naming, and the recency weight below means a thin overlap has to be
# recent too. Below the floor the report stays silent about causes.
MIN_SCORE = 0.35

# Words too common in ticket bodies to correlate on.
STOP_WORDS = {
    "about",
    "after",
    "all",
    "and",
    "are",
    "because",
    "before",
    "been",
    "cannot",
    "could",
    "every",
    "from",
    "have",
    "into",
    "onto",
    "issue",
    "out",
    "please",
    "should",
    "that",
    "the",
    "their",
    "then",
    "there",
    "these",
    "this",
    "ticket",
    "was",
    "were",
    "what",
    "when",
    "which",
    "with",
    "would",
    "you",
    "your",
}

_TOKEN_RE = re.compile(r"[a-z0-9_]{3,}")


def tokenize(text: str) -> set:
    """The meaningful words of a string: lowercased, stop words removed."""
    return {
        token for token in _TOKEN_RE.findall(text.lower()) if token not in STOP_WORDS
    }


class ChangesClient(Protocol):
    """What the check needs from a change source; the suite fakes this."""

    def recent_changes(self, repo: str, since: datetime) -> List[dict]:
        """Commits in ``repo`` after ``since``, newest first or not."""
        ...

    def changed_paths(self, repo: str, sha: str) -> List[str]:
        """The file paths one commit touched."""
        ...


class GitHubChangesClient:
    """Reads recent commits from the GitHub API with the configured token."""

    def __init__(self, token: str, base_url: str = "https://api.github.com"):
        self._token = token
        self._base_url = base_url

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
        }

    def recent_changes(self, repo: str, since: datetime) -> List[dict]:
        response = httpx.get(
            f"{self._base_url}/repos/{repo}/commits",
            params={"since": since.isoformat(), "per_page": 30},
            headers=self._headers(),
            timeout=10.0,
        )
        response.raise_for_status()
        commits = []
        for item in response.json():
            commit = item.get("commit") or {}
            message = str(commit.get("message") or "")
            commits.append(
                {
                    "sha": item.get("sha", ""),
                    "message": message.splitlines()[0] if message else "",
                    "committed_at": ((commit.get("committer") or {}).get("date") or ""),
                    "author": (item.get("author") or {}).get("login", ""),
                }
            )
        return commits

    def changed_paths(self, repo: str, sha: str) -> List[str]:
        response = httpx.get(
            f"{self._base_url}/repos/{repo}/commits/{sha}",
            headers=self._headers(),
            timeout=10.0,
        )
        response.raise_for_status()
        return [
            str(entry.get("filename") or "")
            for entry in response.json().get("files", [])
        ]


def _age_days(committed_at: str, now: datetime) -> Optional[float]:
    """Days between a commit and ``now``, or None when the date is unreadable."""
    if not committed_at:
        return None
    try:
        stamp = datetime.fromisoformat(committed_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (now - stamp).total_seconds() / 86_400


def score_change(
    event: TicketEvent, change: dict, window_days: int, now: datetime
) -> Tuple[float, List[str]]:
    """Score one change against the ticket: coverage of its words, by recency.

    Coverage counts how many of the ticket's own words the change message
    carries, capped at one shared third being as good as it gets. Recency
    decays linearly across the window, so a change older than the window
    scores zero and cannot qualify at all.
    """
    ticket_tokens = tokenize(f"{event.title} {event.body} {' '.join(event.labels)}")
    change_tokens = tokenize(change.get("message", ""))
    overlap = sorted(ticket_tokens & change_tokens)
    coverage = min(1.0, len(overlap) / 3.0)
    age = _age_days(change.get("committed_at", ""), now)
    if age is None:
        recency = 0.0
    else:
        recency = max(0.0, 1.0 - age / window_days)
    return round(coverage * recency, 2), overlap


def check(
    event: TicketEvent,
    settings: AgentSettings,
    client: Optional[ChangesClient],
    now: Optional[datetime] = None,
) -> Optional[CodeChange]:
    """The best recent change that explains the ticket, or None.

    Silence is a verdict here: a ticket with no repo, a client that is not
    wired, or a window with nothing above the floor all answer None, and the
    report says nothing about causes.
    """
    if client is None or not event.repo:
        return None
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=settings.codecheck_window_days)
    best: Optional[Tuple[float, List[str], dict]] = None
    for change in client.recent_changes(event.repo, since):
        score, overlap = score_change(
            event, change, settings.codecheck_window_days, now
        )
        if best is None or score > best[0]:
            best = (score, overlap, change)
    if best is None or best[0] < MIN_SCORE:
        return None
    score, overlap, change = best
    return CodeChange(
        sha=change.get("sha", ""),
        title=change.get("message", ""),
        author=change.get("author", ""),
        committed_at=change.get("committed_at", ""),
        changed_paths=client.changed_paths(event.repo, change.get("sha", "")),
        score=score,
        evidence=overlap[:8],
    )


def build_fix_proposal(event: TicketEvent, change: CodeChange) -> FixProposal:
    """Sketch the fix a human would review if they accepted the correlation.

    The proposal names the branch it would use and the files the suspect change
    touched; the outline is the shape a pull request would follow, not a patch.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", event.title.lower()).strip("-")[:40]
    files = change.changed_paths[:5]
    evidence = ", ".join(change.evidence[:4]) or "no shared words"
    return FixProposal(
        branch=f"fix/{slug}-{change.sha[:7]}",
        files=files,
        patch_outline=[
            f"reproduce the ticket: {event.title}",
            "add a failing test that mirrors the ticket's scenario",
            (
                f"adjust {files[0]} where the suspect change landed"
                if files
                else "adjust the code the suspect change touched"
            ),
            "run the suite, then open the pull request for review",
        ],
        rationale=(
            f"{change.sha[:7]} shares {len(change.evidence)} word(s) with the "
            f"ticket ({evidence}); it landed {change.committed_at}."
        ),
    )
