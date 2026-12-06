"""The normalizers are the only place that knows a tracker's field names."""

from src.agent.webhooks import (
    normalize_github_event,
    normalize_linear_event,
)


def test_github_normalizer_maps_issue_fields():
    payload = {
        "action": "labeled",
        "issue": {
            "number": 7,
            "title": "Payments timing out",
            "body": "p99 above two seconds",
            "labels": [{"name": "perf"}, {"name": "sev2"}],
        },
        "repository": {"full_name": "davioc/shop"},
    }
    event = normalize_github_event(payload, "d-7")
    assert event.source == "github"
    assert event.event_type == "issues.labeled"
    assert event.ticket_id == "davioc/shop#7"
    assert event.title == "Payments timing out"
    assert event.labels == ["perf", "sev2"]
    assert event.delivery_id == "d-7"
    assert event.repo == "davioc/shop"


def test_linear_normalizer_maps_data_fields():
    payload = {
        "type": "Issue.update",
        "data": {
            "id": "LIN-5",
            "title": "Redis unreachable from workers",
            "description": "connection refused",
            "labels": [{"name": "infra"}],
        },
    }
    event = normalize_linear_event(payload, "d-5")
    assert event.source == "linear"
    assert event.event_type == "Issue.update"
    assert event.ticket_id == "LIN-5"
    assert event.body == "connection refused"
    assert event.labels == ["infra"]
    assert event.repo == ""
