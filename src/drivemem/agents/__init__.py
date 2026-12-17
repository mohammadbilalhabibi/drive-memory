"""Agents: the in-car assistant and the separate trip planner."""

import os

# This project does not use the A2A SDK's legacy tracing; switching it off also silences its
# deprecation warning. Set before any a2a module is imported.
os.environ.setdefault("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED", "false")
