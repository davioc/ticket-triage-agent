"""Environment-backed settings, read once per process through pydantic-settings."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    """Every knob the agent reads from the environment, with its default.

    The prefix keeps the names unambiguous against a shell that also runs the
    triage engine: ``AGENT_MODE``, ``AGENT_LINEAR_WEBHOOK_SECRET`` and so on.
    """

    model_config = SettingsConfigDict(env_prefix="AGENT_")

    # mock keeps the suite and local runs deterministic; ollama routes the
    # severity verdict through a local OpenAI-compatible model server.
    mode: str = "mock"
    max_body_bytes: int = 65_536

    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    ollama_model: str = "llama3.2:latest"

    # Per-source signing secrets. A source without a secret is not accepted:
    # an endpoint that cannot verify a delivery is not a webhook endpoint.
    github_webhook_secret: str = ""
    linear_webhook_secret: str = ""

    # Code-change check: the token lets the agent read recent commits from
    # GitHub for the repo a ticket names. Without one the check stays silent
    # rather than failing a triage that never asked for it.
    github_token: str = ""
    codecheck_window_days: int = 14

    # Postmortem citations: the base URL of the after-action-rca instance whose
    # /search ranks stored postmortems for a ticket's words. Empty keeps the
    # agent self-contained: proposals go out uncited rather than failing.
    afteraction_url: str = ""
    afteraction_top_k: int = 3
