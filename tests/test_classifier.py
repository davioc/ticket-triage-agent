"""The classifier: mock tiers are deterministic, the model path is validated."""

from types import SimpleNamespace

import pytest

from src.agent.classifier import (
    ClassifierError,
    classify,
    classify_mock,
    classify_ollama,
)
from src.agent.config import AgentSettings
from src.agent.schema import TicketEvent


def event(title: str, body: str = "") -> TicketEvent:
    return TicketEvent(
        source="linear", event_type="Issue", ticket_id="T-1", title=title, body=body
    )


@pytest.mark.parametrize(
    "title,body,expected",
    [
        ("Checkout outage", "", "critical"),
        ("Suspected data loss in orders", "", "critical"),
        ("Crash on submit", "Unhandled exception", "high"),
        ("Checkout timeout after retries", "", "high"),
        ("Search feels slow", "", "medium"),
        ("Docs typo", "A wording nit", "low"),
    ],
)
def test_mock_tiers(title: str, body: str, expected: str):
    severity, rationale = classify_mock(event(title, body))
    assert severity == expected
    assert rationale


class FakeClient:
    def __init__(self, content: str):
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kwargs: SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
                )
            )
        )


def test_ollama_verdict_is_parsed():
    client = FakeClient('{"severity": "high", "rationale": "timeout in payments"}')
    severity, rationale = classify_ollama(event("slow"), AgentSettings(), client=client)
    assert severity == "high"
    assert rationale == "timeout in payments"


def test_ollama_unknown_severity_raises():
    client = FakeClient('{"severity": "apocalyptic", "rationale": "x"}')
    with pytest.raises(ClassifierError):
        classify_ollama(event("slow"), AgentSettings(), client=client)


def test_ollama_unreadable_content_raises():
    client = FakeClient("not json")
    with pytest.raises(ClassifierError):
        classify_ollama(event("slow"), AgentSettings(), client=client)


def test_classify_dispatches_on_mode():
    settings = AgentSettings(mode="mock")
    severity, _ = classify(event("Crash on submit"), settings)
    assert severity == "high"
