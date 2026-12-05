"""The pipeline attaches an action to every severity, and names its mode."""

from src.agent.config import AgentSettings
from src.agent.pipeline import RECOMMENDED_ACTIONS, triage
from src.agent.schema import TicketEvent


def event(title: str = "Crash on submit") -> TicketEvent:
    return TicketEvent(
        source="linear", event_type="Issue", ticket_id="T-9", title=title
    )


def test_triage_maps_severity_to_action():
    report = triage(event(), AgentSettings(mode="mock"))
    assert report.severity == "high"
    assert report.recommended_action == RECOMMENDED_ACTIONS["high"]
    assert report.ticket_id == "T-9"


def test_triage_names_the_mode_in_the_report():
    report = triage(event(), AgentSettings(mode="mock"))
    assert "mock" in report.triage_mode


def test_every_severity_has_an_action():
    from src.agent.classifier import SEVERITIES

    assert set(RECOMMENDED_ACTIONS) == set(SEVERITIES)
