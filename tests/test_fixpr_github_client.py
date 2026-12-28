"""The real GitHub client must move the branch ref after creating the commit.

The hermetic suite fakes the pull-request client, so nothing there models
refs; the loop demo caught a GitHub 422 "no commits between base and head"
because commit_operations created the commit object and left the branch
pointing at the base.
"""

import httpx

from src.agent import fixpr


class FakeResponse:
    def __init__(self, payload=None, status_code=201):
        self._payload = payload or {}
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"status {self.status_code}")

    def json(self):
        return self._payload


def test_commit_operations_moves_the_branch_ref(monkeypatch):
    calls = []

    def fake_get(url, *args, **kwargs):
        calls.append(("GET", url))
        return FakeResponse({"tree": {"sha": "tree-base"}})

    def fake_post(url, *args, **kwargs):
        calls.append(("POST", url))
        if url.endswith("/git/blobs"):
            return FakeResponse({"sha": "blob-1"})
        if url.endswith("/git/trees"):
            return FakeResponse({"sha": "tree-1"})
        return FakeResponse({"sha": "commit-1"})

    def fake_patch(url, *args, **kwargs):
        calls.append(("PATCH", url, kwargs.get("json")))
        return FakeResponse({"ref": url})

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(httpx, "patch", fake_patch)

    client = fixpr.GitHubPullRequestClient("token")
    sha = client.commit_operations(
        "owner/repo",
        "fix/demo",
        "base-sha",
        [fixpr.Operation(path="app.py", content="new content")],
        "revert demo",
    )

    assert sha == "commit-1"
    patch_calls = [call for call in calls if call[0] == "PATCH"]
    assert patch_calls == [
        (
            "PATCH",
            f"{client._base_url}/repos/owner/repo/git/refs/heads/fix/demo",
            {"sha": "commit-1"},
        )
    ]
    commit_post = next(
        index
        for index, call in enumerate(calls)
        if call[0] == "POST" and call[1].endswith("/git/commits")
    )
    assert commit_post < next(
        index for index, call in enumerate(calls) if call[0] == "PATCH"
    )
