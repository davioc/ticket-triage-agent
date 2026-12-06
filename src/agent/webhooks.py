"""The webhook contract: verification order, per-source normalizers, ledger.

The verification order is the whole point of the endpoint, so it is stated once
here and followed by every source:

1. Is the source configured? If not, 503 naming it. Nothing arriving can be
   verified, and an endpoint that accepts unverifiable events is not a webhook.
2. Is the body inside the size ceiling? 413 if not, before any parsing.
3. Does the signature match the raw bytes? 403 if not, before any parsing.
4. Is the payload readable? 400 naming what was unreadable.
5. Is this event worth triaging? 200 with a reason if not, because a sender
   retries a 4xx and would turn one ping into a dozen requests.
6. Have we already handled this delivery id? 200 with ``duplicate`` and no
   classification call.

The normalizers turn a tracker's own field names into ``TicketEvent``; they are
the only place that is allowed to know them.
"""

import hashlib
import hmac
import json
from collections import OrderedDict
from typing import Any, Dict, Optional

from src.agent.schema import TicketEvent

GITHUB_EVENT_HEADER = "X-GitHub-Event"
GITHUB_SIGNATURE_HEADER = "X-Hub-Signature-256"
GITHUB_SIGNATURE_PREFIX = "sha256="

LINEAR_EVENT_HEADER = "Linear-Event"
LINEAR_SIGNATURE_HEADER = "Linear-Signature"
LINEAR_DELIVERY_HEADER = "Linear-Delivery"

GITHUB_DELIVERY_HEADER = "X-GitHub-Delivery"

# The signature scheme differs, but only in the header name and whether the
# digest is prefixed; the HMAC itself is the same, so one table describes both.
SIGNATURE_PREFIXES = {"github": GITHUB_SIGNATURE_PREFIX, "linear": ""}


class WebhookRejected(Exception):
    """A delivery the endpoint refuses, with the status code and reason to say so."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


def parse_body(raw: bytes) -> Dict[str, Any]:
    """Decode the raw bytes as JSON, or reject with 400 naming the problem."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WebhookRejected(400, f"body is not readable JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise WebhookRejected(400, "body is a JSON value but not an object")
    return payload


def verify_signature(
    secret: str, raw: bytes, header_value: Optional[str], source: str
) -> bool:
    """Compare the HMAC of the raw bytes against the delivered signature.

    The comparison is constant-time, and the prefixed scheme (GitHub) strips
    its prefix before comparing so both sources share one code path.
    """
    if not header_value:
        return False
    prefix = SIGNATURE_PREFIXES.get(source, "")
    if prefix and not header_value.startswith(prefix):
        return False
    supplied = header_value[len(prefix) :] if prefix else header_value
    digest = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, supplied)


def normalize_github_event(payload: Dict[str, Any], delivery_id: str) -> TicketEvent:
    """Map a GitHub ``issues`` delivery onto the shared event shape."""
    issue = payload.get("issue") or {}
    action = str(payload.get("action", ""))
    repo = (payload.get("repository") or {}).get("full_name", "")
    labels = [str(label.get("name", "")) for label in issue.get("labels", []) if label]
    return TicketEvent(
        source="github",
        event_type=f"issues.{action}" if action else "issues",
        ticket_id=(
            f"{repo}#{issue.get('number', '?')}"
            if repo
            else f"#{issue.get('number', '?')}"
        ),
        title=str(issue.get("title", "")),
        body=str(issue.get("body") or ""),
        labels=labels,
        delivery_id=delivery_id,
        repo=repo,
    )


def normalize_linear_event(payload: Dict[str, Any], delivery_id: str) -> TicketEvent:
    """Map a Linear delivery (``data`` holds the issue) onto the shared shape."""
    data = payload.get("data") or {}
    labels = [str(label.get("name", "")) for label in data.get("labels", []) if label]
    return TicketEvent(
        source="linear",
        event_type=str(payload.get("type") or payload.get("action") or "issue"),
        ticket_id=str(data.get("id") or data.get("identifier") or "?"),
        title=str(data.get("title", "")),
        body=str(data.get("description") or ""),
        labels=labels,
        delivery_id=delivery_id,
    )


NORMALIZERS = {"github": normalize_github_event, "linear": normalize_linear_event}

# Event types worth triaging. A tracker sends plenty of lifecycle noise
# (starred, unstarred, deleted, comment-on-closed); triaging it burns model
# tokens and buries the tickets that matter.
ACTIONABLE_GITHUB_ACTIONS = {"opened", "edited", "reopened", "labeled"}
ACTIONABLE_LINEAR_TYPES = {"Issue", "Issue.create", "Issue.update"}


def is_actionable(event: TicketEvent) -> bool:
    """Whether the normalized event carries something worth classifying."""
    if not event.title.strip():
        return False
    if event.source == "github":
        return event.event_type.removeprefix("issues.") in ACTIONABLE_GITHUB_ACTIONS
    if event.source == "linear":
        return event.event_type in ACTIONABLE_LINEAR_TYPES
    return True


class DeliveryLedger:
    """Remembered delivery ids, oldest first, capped so a stuck sender cannot
    grow the process without bound. Replays answer 200 ``duplicate``."""

    def __init__(self, max_entries: int = 10_000):
        self._seen: "OrderedDict[str, bool]" = OrderedDict()
        self._max_entries = max_entries

    def seen(self, delivery_id: str) -> bool:
        """True if this id was handled before; records it either way."""
        if not delivery_id:
            return False
        if delivery_id in self._seen:
            self._seen.move_to_end(delivery_id)
            return True
        self._seen[delivery_id] = True
        while len(self._seen) > self._max_entries:
            self._seen.popitem(last=False)
        return False


def delivery_ledger() -> DeliveryLedger:
    """The process-wide ledger the webhook routes share."""
    if not hasattr(delivery_ledger, "_ledger"):
        delivery_ledger._ledger = DeliveryLedger()
    return delivery_ledger._ledger


class EventStore:
    """Recently triaged events, keyed by ticket id.

    The fix-PR endpoint points at tickets by id, so the agent has to remember
    what it already triaged. Capped like the ledger, so a long-lived process
    cannot grow without bound.
    """

    def __init__(self, max_entries: int = 500):
        self._recent: "OrderedDict[str, tuple]" = OrderedDict()
        self._max_entries = max_entries

    def record(self, event: TicketEvent, report) -> None:
        """Remember one triaged event and its report under the ticket id."""
        self._recent[event.ticket_id] = (event, report)
        self._recent.move_to_end(event.ticket_id)
        while len(self._recent) > self._max_entries:
            self._recent.popitem(last=False)

    def get(self, ticket_id: str):
        """The stored ``(event, report)`` pair, or None when never triaged."""
        entry = self._recent.get(ticket_id)
        if entry is not None:
            self._recent.move_to_end(ticket_id)
        return entry


def event_store() -> EventStore:
    """The process-wide store the ingest and fix-PR routes share."""
    if not hasattr(event_store, "_store"):
        event_store._store = EventStore()
    return event_store._store
