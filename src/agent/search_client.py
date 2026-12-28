"""Retrieval from after-action-rca: read-only citations for fix proposals.

The knowledge service ranks stored postmortems for a query; this client asks
it for the top-k hits and hands them back. Read-only by design: nothing here
writes, and every failure travels as SearchError so the triage that asked can
degrade to an uncited proposal instead of failing.
"""

from dataclasses import dataclass
from typing import List, Optional, Protocol

import httpx

SEARCH_PATH = "/api/v1/search"


@dataclass(frozen=True)
class SearchHit:
    """One ranked hit, in the shape POST /api/v1/search answers with."""

    rank: int
    score: float
    file_path: str
    title: str = ""
    heading: str = ""
    excerpt: str = ""


class SearchError(RuntimeError):
    """The retrieval service could not answer; the caller degrades."""


class SearchClient(Protocol):
    """What citing needs from a retrieval service; the suite fakes this."""

    def search(self, query: str, top_k: int) -> List[SearchHit]: ...


class HttpSearchClient:
    """Talks to one after-action-rca instance over plain HTTPS JSON."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 10.0,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    def search(self, query: str, top_k: int) -> List[SearchHit]:
        try:
            with httpx.Client(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = client.post(
                    f"{self._base_url}{SEARCH_PATH}",
                    json={"query": query, "topK": top_k},
                )
        except httpx.HTTPError as exc:
            raise SearchError(f"search request failed: {exc}") from exc
        if response.status_code != 200:
            raise SearchError(f"search answered {response.status_code}")
        return [
            SearchHit(
                rank=int(item.get("rank") or 0),
                score=float(item.get("score") or 0.0),
                file_path=str(item.get("filePath") or ""),
                title=str(item.get("title") or ""),
                heading=str(item.get("heading") or ""),
                excerpt=str(item.get("excerpt") or ""),
            )
            for item in (response.json().get("results") or [])
        ]
