"""Agent-run error vocabulary shared by the harness adapter (which writes these
``RunResult.error`` prefixes) and the agent_runs ledger (which classifies finished
attempts by them — ``storage.agent_runs.is_retryable_attempt``)."""

from __future__ import annotations

# Error prefixes of attempts that never reached the agent (retryable, M1).
SUBMIT_FAILED_PREFIX = "submit failed"
SUBMIT_HTTP_PREFIX = "submit returned HTTP"
ORPHANED_PREFIX = "orphaned:"
# alt-agi shut down gracefully while the run was active (the gateway run was stopped).
SHUTDOWN_PREFIX = "shutdown:"
# The gateway answered 404 for the run repeatedly while alt-agi polled its status.
GATEWAY_LOST_PREFIX = "gateway lost run:"
