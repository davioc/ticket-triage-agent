"""Citations are read-only, optional, and an outage never bites the triage."""

from datetime import datetime, timezone

import httpx
import pytest

from src.agent import search_client
from src.agent.config import AgentSettings
from src.agent.fixpr import proposal_body
from src.agent.pipeline import triage
from src.agent.schema import CodeChange, FixProposal, PostmortemCitation, TicketEvent

RESULTS = [
    {
        "rank": 1,
        "score": 0.9123,
        "filePath": "incidents/pgbouncer-pool.md",
        "title": "Pool exhaustion under checkout load",
        "heading": "Root cause",
        "date": "2026-11-02",
        "excerpt": "The pool ran dry after the deploy.",
    }
]


def test_http_client_parses_the_search_contract():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"query": "q", "results": RESULTS})
    )
    client = search_client.HttpSearchClient("https://aa.example", transport=transport)
    hits = client.search("pool exhaustion", 3)
    assert hits[0].file_path == "incidents/pgbouncer-pool.md"
    assert hits[0].title == "Pool exhaustion under checkout load"
    assert hits[0].score == 0.9123


def test_http_client_raises_on_an_error_status():
    transport = httpx.MockTransport(lambda request: httpx.Response(429))
    client = search_client.HttpSearchClient("https://aa.example", transport=transport)
    with pytest.raises(search_client.SearchError):
        client.search("pool exhaustion", 3)


def test_http_client_raises_when_the_service_is_unreachable():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    transport = httpx.MockTransport(refuse)
    client = search_client.HttpSearchClient("https://aa.example", transport=transport)
    with pytest.raises(search_client.SearchError):
        client.search("pool exhaustion", 3)


class StubSearch:
    """Canned hits, or an outage; records every query the pipeline asked."""

    def __init__(self, hits=None, error=None):
        self.hits = hits or []
        self.error = error
        self.calls = []

    def search(self, query, top_k):
        self.calls.append((query, top_k))
        if self.error is not None:
            raise self.error
        return self.hits


class StubChanges:
    """One recent commit whose message carries the ticket's words."""

    def recent_changes(self, repo, since):
        return [
            {
                "sha": "abc1234def",
                "message": "fix pgbouncer pool exhaustion under checkout load",
                "committed_at": datetime.now(timezone.utc).isoformat(),
                "author": "dev",
            }
        ]

    def changed_paths(self, repo, sha):
        return ["src/pool.py"]


def ticket():
    return TicketEvent(
        source="github",
        event_type="issues.opened",
        ticket_id="davioc/storefront#412",
        title="checkout returns 500",
        body="pgbouncer pool exhausted",
        repo="davioc/storefront",
    )


def test_triage_cites_when_a_service_is_configured():
    stub = StubSearch(
        hits=[
            search_client.SearchHit(
                rank=1,
                score=0.91,
                file_path="incidents/pgbouncer-pool.md",
                title="Pool exhaustion",
                excerpt="The pool ran dry.",
            )
        ]
    )
    settings = AgentSettings(afteraction_url="https://aa.example")
    report = triage(ticket(), settings, StubChanges(), stub)
    assert report.fix_proposal is not None
    assert report.fix_proposal.citations[0].file_path == "incidents/pgbouncer-pool.md"
    assert stub.calls[0][1] == settings.afteraction_top_k


def test_triage_stays_uncited_without_a_service():
    stub = StubSearch(
        hits=[search_client.SearchHit(rank=1, score=0.9, file_path="a.md")]
    )
    report = triage(ticket(), AgentSettings(), StubChanges(), stub)
    assert report.fix_proposal is not None
    assert report.fix_proposal.citations == []
    assert stub.calls == []


def test_triage_survives_a_retrieval_outage():
    stub = StubSearch(error=search_client.SearchError("down"))
    settings = AgentSettings(afteraction_url="https://aa.example")
    report = triage(ticket(), settings, StubChanges(), stub)
    assert report.severity
    assert report.fix_proposal.citations == []


def test_proposal_body_carries_the_citations():
    change = CodeChange(
        sha="abc1234def",
        title="fix pool",
        changed_paths=["src/pool.py"],
        evidence=["pool"],
    )
    proposal = FixProposal(
        branch="fix/x",
        citations=[
            PostmortemCitation(
                file_path="incidents/pgbouncer-pool.md",
                title="Pool exhaustion",
                score=0.91,
                excerpt="The pool ran dry.",
            )
        ],
    )
    body = proposal_body(ticket(), change, proposal)
    assert "## Related postmortems" in body
    assert "incidents/pgbouncer-pool.md" in body


def test_proposal_body_without_citations_has_no_section():
    change = CodeChange(sha="abc1234def", title="fix pool")
    body = proposal_body(ticket(), change, FixProposal(branch="fix/x"))
    assert "Related postmortems" not in body
