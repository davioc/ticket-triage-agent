"""The webhook endpoint's policy order, one refusal per test, happy path last."""

import hashlib
import hmac

import pytest
from fastapi.testclient import TestClient

from src.agent.config import AgentSettings
from src.agent.main import create_app

GITHUB_ISSUES_PAYLOAD = {
    "action": "opened",
    "issue": {
        "number": 42,
        "title": "Checkout down for all users",
        "body": "Every payment attempt 502s since the deploy.",
        "labels": [{"name": "sev1"}],
    },
    "repository": {"full_name": "davioc/shop"},
}

LINEAR_ISSUE_PAYLOAD = {
    "type": "Issue",
    "data": {
        "id": "LIN-123",
        "title": "Login page throws a crash on submit",
        "description": "Unhandled exception when the form posts.",
        "labels": [],
    },
}


def make_settings(**overrides) -> AgentSettings:
    base = {
        "mode": "mock",
        "github_webhook_secret": "gh-secret",
        "linear_webhook_secret": "lin-secret",
    }
    base.update(overrides)
    return AgentSettings(**base)


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(make_settings()))


def signed_headers(source: str, secret: str, body: bytes, delivery_id: str) -> dict:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    signature = f"sha256={digest}" if source == "github" else digest
    if source == "github":
        return {
            "X-GitHub-Event": "issues",
            "X-Hub-Signature-256": signature,
            "X-GitHub-Delivery": delivery_id,
        }
    return {
        "Linear-Event": "Issue",
        "Linear-Signature": signature,
        "Linear-Delivery": delivery_id,
    }


def post_webhook(
    client: TestClient,
    source: str,
    secret: str,
    payload,
    delivery_id: str,
    headers=None,
):
    import json

    body = json.dumps(payload).encode("utf-8")
    merged = signed_headers(source, secret, body, delivery_id)
    if headers:
        merged.update(headers)
    return client.post(f"/api/v1/webhooks/{source}", content=body, headers=merged)


def test_unknown_source_is_503(client: TestClient):
    response = client.post("/api/v1/webhooks/jira", content=b"{}", headers={})
    assert response.status_code == 503
    assert "jira" in response.json()["reason"]


def test_source_without_secret_is_503():
    client = TestClient(create_app(make_settings(linear_webhook_secret="")))
    response = client.post("/api/v1/webhooks/linear", content=b"{}", headers={})
    assert response.status_code == 503
    assert "signing secret" in response.json()["reason"]


def test_oversize_body_is_413():
    client = TestClient(create_app(make_settings(max_body_bytes=32)))
    response = post_webhook(client, "github", "gh-secret", GITHUB_ISSUES_PAYLOAD, "d-1")
    assert response.status_code == 413
    assert "ceiling" in response.json()["reason"]


def test_bad_signature_is_403(client: TestClient):
    import json

    body = json.dumps(GITHUB_ISSUES_PAYLOAD).encode("utf-8")
    headers = signed_headers("github", "gh-secret", body, "d-bad")
    headers["X-Hub-Signature-256"] = "sha256=" + "0" * 64
    response = client.post("/api/v1/webhooks/github", content=body, headers=headers)
    assert response.status_code == 403
    assert "signature" in response.json()["reason"]


def test_unreadable_body_is_400(client: TestClient):
    body = b"not json at all"
    headers = signed_headers("github", "gh-secret", body, "d-parse")
    response = client.post("/api/v1/webhooks/github", content=body, headers=headers)
    assert response.status_code == 400
    assert "JSON" in response.json()["reason"]


def test_non_actionable_event_is_200_with_reason(client: TestClient):
    payload = dict(GITHUB_ISSUES_PAYLOAD, action="closed")
    response = post_webhook(client, "github", "gh-secret", payload, "d-closed")
    assert response.status_code == 200
    body = response.json()
    assert body["ingested"] is False
    assert body["reason"]


def test_duplicate_delivery_is_200_and_skips_classification(client: TestClient):
    first = post_webhook(client, "github", "gh-secret", GITHUB_ISSUES_PAYLOAD, "d-dup")
    assert first.status_code == 200 and first.json()["ingested"] is True
    second = post_webhook(client, "github", "gh-secret", GITHUB_ISSUES_PAYLOAD, "d-dup")
    assert second.status_code == 200
    body = second.json()
    assert body["duplicate"] is True
    assert "report" not in body


def test_linear_issue_is_triaged(client: TestClient):
    response = post_webhook(
        client, "linear", "lin-secret", LINEAR_ISSUE_PAYLOAD, "d-lin"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ingested"] is True
    assert body["ticket_id"] == "LIN-123"
    assert body["report"]["severity"] == "high"
    assert body["report"]["recommended_action"]


def test_github_issue_is_triaged(client: TestClient):
    response = post_webhook(
        client, "github", "gh-secret", GITHUB_ISSUES_PAYLOAD, "d-gh"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ticket_id"] == "davioc/shop#42"
    assert body["report"]["severity"] == "critical"


def test_contract_lists_sources_without_secrets(client: TestClient):
    contract = client.get("/api/v1/webhooks").json()
    assert set(contract["sources"]) == {"github", "linear"}
    assert contract["sources"]["github"]["secret_configured"] is True
