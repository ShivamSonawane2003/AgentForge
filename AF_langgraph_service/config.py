"""Compatibility shim for multiagents imports."""

import os
import logging

logger = logging.getLogger("rfq_agent")
TOOL_COMPACT_THRESHOLD = int(os.getenv("TOOL_COMPACT_THRESHOLD", "20"))
QDRANT_URL = os.getenv("QDRANT_URL", "")


