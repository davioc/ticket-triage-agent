"""The ticket triage agent: tracker webhooks in, severity verdicts out.

The package layout mirrors incident-triage-engine so the two services read as
siblings: config and schema first, the webhook contract in webhooks, the
verdict in classifier and pipeline, and the HTTP surface in main.
"""

__version__ = "0.1.0"
