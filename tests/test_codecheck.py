"""The code-change check names a suspect only when the evidence is strong."""

from datetime import datetime, timedelta, timezone

from src.agent.codecheck import MIN_SCORE, build_fix_proposal, check
from src.agent.config import AgentSettings
from src.agent.pipeline import triage
from src.agent.schema import TicketEvent


class FakeChangesClient:
    """Canned commit lists; counts calls so silence can be asserted."""

    def __init__(self, commits=None, paths=None):
        self.commits = commits or []
        self.paths = paths or {}
        self.recent_calls = 0

    def recent_changes(self, repo, since):
        self.recent_calls += 1
        return self.commits

    def changed_paths(self, repo, sha):
        return self.paths.get(sha, [])


def commit(sha, message, days_ago=1, author="octo"):
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return {
        "sha": sha,
        "message": message,
        "committed_at": when.isoformat(),
        "author": author,
    }


def ticket(repo="davioc/storefront"):
    return TicketEvent(
        source="github",
        event_type="issues.opened",
        ticket_id=f"{repo}#412" if repo else "#412",
        title="checkout returns 500 after deploy: pgbouncer pool exhausted",
        body="every checkout fails with a 500 since the last release",
        repo=repo,
    )


def matching_client():
    return FakeChangesClient(
        commits=[
            commit(
                "abc1234def",
                "fix pgbouncer pool exhaustion under checkout load",
                days_ago=2,
            )
        ],
        paths={"abc1234def": ["src/db/pool.py"]},
    )


def test_a_matching_change_is_named_with_its_evidence():
    change = check(ticket(), AgentSettings(), matching_client())
    assert change is not None
    assert change.sha == "abc1234def"
    assert change.score >= MIN_SCORE
    assert "pgbouncer" in change.evidence
    assert change.changed_paths == ["src/db/pool.py"]


def test_a_ticket_without_a_repo_stays_silent():
    client = matching_client()
    assert check(ticket(repo=""), AgentSettings(), client) is None
    assert client.recent_calls == 0


def test_a_missing_client_stays_silent():
    assert check(ticket(), AgentSettings(), None) is None


def test_changes_outside_the_window_cannot_qualify():
    client = FakeChangesClient(
        commits=[
            commit(
                "old1234abc",
                "fix pgbouncer pool exhaustion under checkout load",
                days_ago=30,
            )
        ]
    )
    assert check(ticket(), AgentSettings(), client) is None


def test_thin_overlap_falls_below_the_floor():
    client = FakeChangesClient(
        commits=[commit("tweak1234", "tweak checkout button color")]
    )
    assert check(ticket(), AgentSettings(), client) is None


def test_the_best_change_wins_the_correlation():
    client = FakeChangesClient(
        commits=[
            commit("weak1234aaa", "tweak checkout button color"),
            commit(
                "strong123",
                "fix pgbouncer pool exhaustion under checkout load",
                days_ago=1,
            ),
        ]
    )
    change = check(ticket(), AgentSettings(), client)
    assert change is not None
    assert change.sha == "strong123"


def test_the_proposal_names_branch_files_and_outline():
    change = check(ticket(), AgentSettings(), matching_client())
    proposal = build_fix_proposal(ticket(), change)
    assert proposal.branch.startswith("fix/")
    assert proposal.branch.endswith("-abc1234")
    assert proposal.files == ["src/db/pool.py"]
    assert len(proposal.patch_outline) == 4
    assert "abc1234" in proposal.rationale


def test_triage_carries_the_correlation_when_a_client_is_wired():
    report = triage(ticket(), AgentSettings(), matching_client())
    assert report.code_change is not None
    assert report.fix_proposal is not None


def test_triage_without_a_client_leaves_the_report_silent():
    report = triage(ticket(), AgentSettings())
    assert report.code_change is None
    assert report.fix_proposal is None
