"""Delivering a proposal: turn an accepted correlation into a draft PR.

The diff this opens is the inverse of the suspect commit, computed here from
the commit's own patches and placed onto the repo's current tree. When the
inverse cannot be placed cleanly — the file moved, the change was already
undone, the patch is binary — the endpoint refuses with a reason rather than
forcing code onto a branch.

Every PR opened here is a draft: the agent proposes, a human decides.
"""

import base64
from dataclasses import dataclass
from typing import List, Optional, Protocol

import httpx

from src.agent.schema import CodeChange, FixProposal, TicketEvent


@dataclass(frozen=True)
class Operation:
    """One file change in the revert: a new content, or a deletion."""

    path: str
    content: Optional[str]  # None means remove the file the commit added


class InversionError(Exception):
    """The revert could not be placed; the reason names the obstacle."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class FixPrRefused(Exception):
    """A refusal the endpoint should say verbatim, with its status hint."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _hunks(patch: str) -> List[tuple]:
    """Split a unified diff into (old block, new block) line pairs.

    Context lines belong to both blocks in patch order, which is what makes
    the old block a searchable sequence in the current file.
    """
    hunks: List[tuple] = []
    old: List[str] = []
    new: List[str] = []
    for line in patch.split("\n"):
        if line.startswith("@@"):
            if old or new:
                hunks.append((old, new))
            old, new = [], []
        elif line.startswith("-"):
            old.append(line[1:])
        elif line.startswith("+"):
            new.append(line[1:])
        elif line.startswith(" "):
            old.append(line[1:])
            new.append(line[1:])
        # "\" lines (no-newline markers) carry nothing to place.
    if old or new:
        hunks.append((old, new))
    return hunks


def _is_pure_addition(patch: str) -> bool:
    """True when the commit's patch only adds lines: it created the file."""
    body = [line for line in patch.split("\n") if line and not line.startswith("@@")]
    return bool(body) and all(line.startswith("+") for line in body)


def _find_block(lines: List[str], block: List[str]) -> int:
    width = len(block)
    for start in range(len(lines) - width + 1):
        if lines[start : start + width] == block:
            return start
    raise InversionError("the change no longer applies cleanly to this file")


def invert_patch(content: str, patch: str) -> str:
    """The inverse of one file's patch, placed onto the current content.

    Each hunk's new block (context plus the lines the commit added) must
    appear verbatim in the current file; it is replaced by the hunk's old
    block, which is the state before the commit. A hunk without a placeable
    new block refuses rather than guessing.
    """
    lines = content.split("\n")
    trailing = bool(lines) and lines[-1] == ""
    if trailing:
        lines = lines[:-1]
    for old, new in _hunks(patch):
        if not new:
            raise InversionError(
                "the hunk removes lines with no placement; "
                "the revert cannot be computed"
            )
        start = _find_block(lines, new)
        lines[start : start + len(new)] = old
    result = "\n".join(lines)
    return result + "\n" if trailing else result


def invert_commit(files: List[dict], content_of) -> List[Operation]:
    """The whole revert: one operation per file the suspect commit touched.

    ``content_of`` fetches a path's current content at the base, or None when
    the file is gone; a gone file or a missing patch refuses the whole revert.
    """
    operations: List[Operation] = []
    for entry in files:
        name = entry.get("filename", "?")
        patch = entry.get("patch") or ""
        if not patch:
            raise InversionError(
                f"{name} carries no textual patch; the revert cannot be computed"
            )
        if _is_pure_addition(patch):
            operations.append(Operation(name, None))
            continue
        current = content_of(name)
        if current is None:
            raise InversionError(
                f"{name} is gone from the branch; the revert cannot be placed"
            )
        operations.append(Operation(name, invert_patch(current, patch)))
    return operations


class PullRequestClient(Protocol):
    """What opening a fix PR needs from a forge; the suite fakes this."""

    def default_branch(self, repo: str) -> str: ...

    def ref_sha(self, repo: str, ref: str) -> str: ...

    def commit_files(self, repo: str, sha: str) -> List[dict]: ...

    def file_content(self, repo: str, path: str, ref: str) -> Optional[str]: ...

    def create_branch(self, repo: str, name: str, from_sha: str) -> None: ...

    def commit_operations(
        self,
        repo: str,
        branch: str,
        base_sha: str,
        operations: List[Operation],
        message: str,
    ) -> str: ...

    def open_draft_pr(
        self, repo: str, base: str, head: str, title: str, body: str
    ) -> dict: ...


class GitHubPullRequestClient:
    """Opens the draft PR through the GitHub API with the configured token."""

    def __init__(self, token: str, base_url: str = "https://api.github.com"):
        self._token = token
        self._base_url = base_url

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
        }

    def _get(self, path: str, **params):
        response = httpx.get(
            f"{self._base_url}{path}",
            params=params or None,
            headers=self._headers(),
            timeout=10.0,
        )
        return response

    def _post(self, path: str, payload: dict):
        return httpx.post(
            f"{self._base_url}{path}",
            json=payload,
            headers=self._headers(),
            timeout=10.0,
        )

    def default_branch(self, repo: str) -> str:
        response = self._get(f"/repos/{repo}")
        response.raise_for_status()
        return str(response.json().get("default_branch") or "main")

    def ref_sha(self, repo: str, ref: str) -> str:
        response = self._get(f"/repos/{repo}/git/ref/heads/{ref}")
        if response.status_code == 404:
            raise FixPrRefused(f"branch {ref!r} not found in {repo}")
        response.raise_for_status()
        return str((response.json().get("object") or {}).get("sha") or "")

    def commit_files(self, repo: str, sha: str) -> List[dict]:
        response = self._get(f"/repos/{repo}/commits/{sha}")
        if response.status_code == 404:
            raise FixPrRefused(f"commit {sha[:7]} not found in {repo}")
        response.raise_for_status()
        return list(response.json().get("files") or [])

    def file_content(self, repo: str, path: str, ref: str) -> Optional[str]:
        response = self._get(f"/repos/{repo}/contents/{path}", ref=ref)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        encoded = response.json().get("content") or ""
        return base64.b64decode(encoded).decode("utf-8", errors="replace")

    def create_branch(self, repo: str, name: str, from_sha: str) -> None:
        response = self._post(
            f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{name}", "sha": from_sha}
        )
        if response.status_code == 409:
            raise FixPrRefused(f"branch {name!r} already exists in {repo}")
        response.raise_for_status()

    def commit_operations(
        self,
        repo: str,
        branch: str,
        base_sha: str,
        operations: List[Operation],
        message: str,
    ) -> str:
        base_commit = self._get(f"/repos/{repo}/git/commits/{base_sha}")
        base_commit.raise_for_status()
        base_tree = str((base_commit.json().get("tree") or {}).get("sha") or "")
        tree: List[dict] = []
        for operation in operations:
            sha: Optional[str] = None
            if operation.content is not None:
                blob = self._post(
                    f"/repos/{repo}/git/blobs",
                    {"content": operation.content, "encoding": "utf-8"},
                )
                blob.raise_for_status()
                sha = str(blob.json().get("sha") or "")
            tree.append(
                {"path": operation.path, "mode": "100644", "type": "blob", "sha": sha}
            )
        created = self._post(
            f"/repos/{repo}/git/trees",
            {"base_tree": base_tree, "tree": tree},
        )
        created.raise_for_status()
        commit = self._post(
            f"/repos/{repo}/git/commits",
            {
                "message": message,
                "tree": str((created.json().get("sha") or "")),
                "parents": [base_sha],
            },
        )
        commit.raise_for_status()
        new_sha = str(commit.json().get("sha") or "")
        # A commit object moves nothing on its own: the branch ref has to point
        # at it, or the pull request sees no commits between base and head.
        updated = httpx.patch(
            f"{self._base_url}/repos/{repo}/git/refs/heads/{branch}",
            json={"sha": new_sha},
            headers=self._headers(),
            timeout=10.0,
        )
        updated.raise_for_status()
        return new_sha

    def open_draft_pr(
        self, repo: str, base: str, head: str, title: str, body: str
    ) -> dict:
        response = self._post(
            f"/repos/{repo}/pulls",
            {"title": title, "head": head, "base": base, "body": body, "draft": True},
        )
        response.raise_for_status()
        return response.json()


def proposal_body(event: TicketEvent, change: CodeChange, proposal: FixProposal) -> str:
    """The PR body: why the revert, what it carries, what a reviewer checks."""
    files = ", ".join(change.changed_paths) or "no recorded paths"
    outline = "\n".join(
        f"{index}. {step}" for index, step in enumerate(proposal.patch_outline, start=1)
    )
    citations = ""
    if proposal.citations:
        lines = "\n".join(
            f"- {citation.title or citation.file_path} "
            f"({citation.file_path}, score {citation.score:.2f}): {citation.excerpt}"
            for citation in proposal.citations
        )
        citations = (
            "\n## Related postmortems\n\n"
            "Retrieved from after-action-rca for this ticket's own words:\n\n"
            f"{lines}\n"
        )
    return (
        f"## Why\n\n{proposal.rationale}\n\n"
        f"## What this PR carries\n\n"
        f"The inverse of {change.sha[:7]} ({change.title}), placed on the "
        f"current tree. Opened as a draft by ticket-triage-agent from "
        f"ticket {event.ticket_id}.\n\n"
        f"## Evidence\n\n"
        f"- shared words: {', '.join(change.evidence) or 'none recorded'}\n"
        f"- landed: {change.committed_at or 'unknown'}\n"
        f"- files touched: {files}\n\n"
        f"## Outline for the reviewer\n\n{outline}\n"
        f"{citations}"
    )


def open_fix_pr(
    event: TicketEvent,
    change: CodeChange,
    proposal: FixProposal,
    client: PullRequestClient,
) -> dict:
    """Revert the suspect commit on a fix branch and open a draft PR.

    Every refusal travels as an exception with a reason the endpoint can say
    verbatim; a successful run answers with the branch, the base and the PR.
    """
    base_branch = client.default_branch(event.repo)
    base_sha = client.ref_sha(event.repo, base_branch)
    files = client.commit_files(event.repo, change.sha)
    operations = invert_commit(
        files,
        lambda path: client.file_content(event.repo, path, base_sha),
    )
    client.create_branch(event.repo, proposal.branch, base_sha)
    message = f"Revert {change.sha[:7]}: {change.title}"
    client.commit_operations(event.repo, proposal.branch, base_sha, operations, message)
    pull_request = client.open_draft_pr(
        event.repo,
        base_branch,
        proposal.branch,
        f"Revert {change.sha[:7]}: {change.title}",
        proposal_body(event, change, proposal),
    )
    return {
        "branch": proposal.branch,
        "base": base_branch,
        "reverted": change.sha,
        "pull_request": pull_request,
    }
