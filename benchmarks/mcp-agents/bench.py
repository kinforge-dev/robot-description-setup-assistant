#!/usr/bin/env python3
"""Entry point of the agent benchmark (#267): python3 benchmarks/mcp-agents/bench.py --help."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentbench.__main__ import main

sys.exit(main())
