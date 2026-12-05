"""Severity classification: a deterministic mock and an Ollama-backed verdict.

The mock exists so the suite and local runs stay deterministic and free; the
Ollama path asks a local model for the same JSON shape and falls back to the
mock when the model returns something unusable, because a classifier that
cannot answer should not take the endpoint down with it.
"""

import json
from typing import Any, Dict, Tuple

from src.agent.config import AgentSettings
from src.agent.schema import TicketEvent

SEVERITIES = ("critical", "high", "medium", "low", "informational")

# Keyword tiers, highest first. The tiers are deliberately blunt: this is the
# shape a tired on-call engineer scans for, and the model path can refine it.
CRITICAL_WORDS = ("down", "outage", "data loss", "corrupt", "unreachable", "security")
HIGH_WORDS = ("crash", "error", "timeout", "failing", "exception", "broken")
MEDIUM_WORDS = ("degrad", "slow", "warning", "retry")


class ClassifierError(Exception):
    """The model path could not produce a usable verdict."""


def classify_mock(event: TicketEvent) -> Tuple[str, str]:
    """A deterministic severity verdict from keyword tiers over title and body."""
    text = f"{event.title} {event.body}".lower()
    for word in CRITICAL_WORDS:
        if word in text:
            return "critical", f"matches the critical tier ({word!r})"
    for word in HIGH_WORDS:
        if word in text:
            return "high", f"matches the high tier ({word!r})"
    for word in MEDIUM_WORDS:
        if word in text:
            return "medium", f"matches the medium tier ({word!r})"
    return "low", "no failure keyword matched; treated as routine"


def make_client(settings: AgentSettings):
    """The OpenAI-compatible client pointed at the local model server."""
    from openai import OpenAI

    return OpenAI(base_url=settings.ollama_base_url, api_key="ollama")


PROMPT_TEMPLATE = (
    "You triage support tickets. Reply with JSON only, with the keys "
    '"severity" (one of: {severities}) and "rationale" (one short sentence). '
    "Ticket title: {title}\nTicket body: {body}\nLabels: {labels}"
)


def classify_ollama(
    event: TicketEvent, settings: AgentSettings, client=None
) -> Tuple[str, str]:
    """Ask the local model for a severity verdict, validating what comes back."""
    client = client if client is not None else make_client(settings)
    prompt = PROMPT_TEMPLATE.format(
        severities=", ".join(SEVERITIES),
        title=event.title,
        body=event.body[:2000],
        labels=", ".join(event.labels) or "(none)",
    )
    try:
        response = client.chat.completions.create(
            model=settings.ollama_model,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
        )
        content = response.choices[0].message.content or ""
        verdict: Dict[str, Any] = json.loads(content)
    except Exception as exc:  # transport, parse, or shape failure alike
        raise ClassifierError(f"model verdict unusable: {exc}") from exc
    severity = str(verdict.get("severity", "")).lower()
    if severity not in SEVERITIES:
        raise ClassifierError(f"model returned an unknown severity {severity!r}")
    rationale = str(verdict.get("rationale", "")).strip() or "model gave no rationale"
    return severity, rationale


def classify(event: TicketEvent, settings: AgentSettings) -> Tuple[str, str]:
    """Dispatch on the configured mode; the mock path never raises."""
    if settings.mode == "ollama":
        return classify_ollama(event, settings)
    return classify_mock(event)
