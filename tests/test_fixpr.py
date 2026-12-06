"""The fix-PR route opens a draft revert; every refusal names its obstacle."""

import pytest
from fastapi.testclient import TestClient

from src.agent.config import AgentSettings
from src.agent.fixpr import (
    FixPrRefused,
    InversionError,
    Operation,
    invert_commit,
    invert_patch,
    open_fix_pr,
)
from src.agent.main import create_app
from src.agent.schema import CodeChange, FixProposal, TicketEvent, TicketReport
from src.agent.webhooks import event_store

# One hunk: the commit swapped beta for gamma between two context lines.
PATCH = "@@ -1,3 +1,3 @@\n alpha\n-beta\n+gamma\n delta\n"


class FakePullRequestClient:
    """Canned repo state; records everything the agent asked it to open."""

    def __init__(self, files=None, contents=None, default="main", base_sha="base123"):
        self.files = files or []
        self.contents = contents or {}
        self.default = default
        self.base_sha = base_sha
        self.branches = []
        self.commits = []
        self.prs = []

    def default_branch(self, repo):
        return self.default

    def ref_sha(self, repo, ref):
        if ref != self.default:
            raise FixPrRefused(f"branch {ref!r} not found in {repo}")
        return self.base_sha

    def commit_files(self, repo, sha):
        return self.files

    def file_content(self, repo, path, ref):
        return self.contents.get(path)

    def create_branch(self, repo, name, from_sha):
        self.branches.append(name)

    def commit_operations(self, repo, branch, base_sha, operations, message):
        self.commits.append((branch, message, operations))
        return "commit123"

    def open_draft_pr(self, repo, base, head, title, body):
        self.prs.append(
            {
                "base": base,
                "head": head,
                "title": title,
                "body": body,
                "draft": True,
            }
        )
        return {"number": 7, "html_url": f"https://github.com/{repo}/pull/7"}


def event_and_proposal(ticket_id="davioc/storefront#412"):
    event = TicketEvent(
        source="github",
        event_type="issues.opened",
        ticket_id=ticket_id,
        title="checkout returns 500",
        body="pgbouncer pool exhausted",
        repo="davioc/storefront",
    )
    change = CodeChange(
        sha="abc1234def",
        title="fix pgbouncer pool exhaustion under checkout load",
        committed_at="2026-12-04T00:00:00Z",
        changed_paths=["src/db/pool.py"],
        score=0.86,
        evidence=["pgbouncer", "pool", "checkout"],
    )
    proposal = FixProposal(
        branch="fix/checkout-500-abc1234",
        files=["src/db/pool.py"],
        patch_outline=["reproduce", "test", "adjust", "review"],
        rationale="abc1234 shares words with the ticket.",
    )
    return event, change, proposal


def report_for(event, change, proposal):
    return TicketReport(
        ticket_id=event.ticket_id,
        severity="high",
        rationale="keyword tier",
        recommended_action="assign an engineer today",
        triage_mode="mock",
        code_change=change,
        fix_proposal=proposal,
    )


def test_invert_patch_restores_the_pre_commit_lines():
    content = "alpha\ngamma\ndelta\n"
    assert invert_patch(content, PATCH) == "alpha\nbeta\ndelta\n"


def test_invert_patch_refuses_when_the_new_block_is_gone():
    with pytest.raises(InversionError):
        invert_patch("alpha\ngamma\nomega\n", PATCH)


def test_a_pure_addition_reverts_to_a_deletion():
    operations = invert_commit(
        [{"filename": "src/new.py", "patch": "@@ -0,0 +1,2 @@\n+one\n+two\n"}],
        lambda path: "one\ntwo\n",
    )
    assert operations == [Operation("src/new.py", None)]


def test_a_missing_patch_refuses_the_revert():
    with pytest.raises(InversionError):
        invert_commit([{"filename": "bin/x", "patch": ""}], lambda path: "x")


def test_a_gone_file_refuses_the_revert():
    with pytest.raises(InversionError):
        invert_commit([{"filename": "src/a.py", "patch": PATCH}], lambda path: None)


def test_open_fix_pr_reverts_on_a_fix_branch_and_opens_a_draft():
    client = FakePullRequestClient(
        files=[{"filename": "src/db/pool.py", "patch": PATCH}],
        contents={"src/db/pool.py": "alpha\ngamma\ndelta\n"},
    )
    event, change, proposal = event_and_proposal()
    result = open_fix_pr(event, change, proposal, client)
    assert result["branch"] == "fix/checkout-500-abc1234"
    assert result["base"] == "main"
    assert result["reverted"] == "abc1234def"
    assert client.branches == ["fix/checkout-500-abc1234"]
    assert client.commits[0][2] == [Operation("src/db/pool.py", "alpha\nbeta\ndelta\n")]
    assert client.prs[0]["draft"] is True
    assert client.prs[0]["title"].startswith("Revert abc1234")


def post_fix_pr(client, ticket_id):
    return client.post("/api/v1/fix-pr", json={"ticket_id": ticket_id})


def test_fix_pr_needs_a_ticket_id():
    client = TestClient(create_app(AgentSettings(github_token="t")))
    assert client.post("/api/v1/fix-pr", json={}).status_code == 400


def test_fix_pr_refuses_an_unknown_ticket():
    client = TestClient(create_app(AgentSettings(github_token="t")))
    response = post_fix_pr(client, "nobody#1")
    assert response.status_code == 404
    assert "on file" in response.json()["reason"]


def test_fix_pr_refuses_a_ticket_without_a_correlation():
    event, _, _ = event_and_proposal("davioc/storefront#413")
    plain = report_for(event, None, None)
    plain.code_change = None
    plain.fix_proposal = None
    event_store().record(event, plain)
    client = TestClient(create_app(AgentSettings(github_token="t")))
    response = post_fix_pr(client, "davioc/storefront#413")
    assert response.status_code == 409


def test_fix_pr_needs_a_token_to_open_anything():
    event, change, proposal = event_and_proposal("davioc/storefront#414")
    event_store().record(event, report_for(event, change, proposal))
    client = TestClient(create_app(AgentSettings()))
    response = post_fix_pr(client, "davioc/storefront#414")
    assert response.status_code == 503


def test_fix_pr_opens_the_draft_when_the_revert_places():
    event, change, proposal = event_and_proposal("davioc/storefront#415")
    event_store().record(event, report_for(event, change, proposal))
    fake = FakePullRequestClient(
        files=[{"filename": "src/db/pool.py", "patch": PATCH}],
        contents={"src/db/pool.py": "alpha\ngamma\ndelta\n"},
    )
    client = TestClient(create_app(AgentSettings(github_token="t"), pr_client=fake))
    response = post_fix_pr(client, "davioc/storefront#415")
    assert response.status_code == 200
    body = response.json()
    assert body["branch"] == "fix/checkout-500-abc1234"
    assert body["pull_request"]["number"] == 7
    assert fake.prs[0]["draft"] is True


def test_fix_pr_refuses_when_the_revert_cannot_place():
    event, change, proposal = event_and_proposal("davioc/storefront#416")
    event_store().record(event, report_for(event, change, proposal))
    fake = FakePullRequestClient(
        files=[{"filename": "src/db/pool.py", "patch": PATCH}],
        contents={"src/db/pool.py": "alpha\ngamma\nomega\n"},
    )
    client = TestClient(create_app(AgentSettings(github_token="t"), pr_client=fake))
    response = post_fix_pr(client, "davioc/storefront#416")
    assert response.status_code == 422
    assert "no longer applies" in response.json()["reason"]
    assert fake.branches == []
    assert fake.prs == []
