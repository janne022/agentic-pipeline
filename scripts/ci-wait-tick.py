#!/usr/bin/env python3
"""Hermes cron no-agent adapter; code and policy live in hermes_pipeline.ci_wait."""
from pathlib import Path
import os
import sys

repo = Path(os.environ.get("HERMES_PIPELINE_REPO", Path.home() / "projects" / "hermes-pipeline"))
sys.path.insert(0, str(repo / "src"))
from hermes_pipeline.ci_wait import main

if __name__ == "__main__":
    raise SystemExit(main(["tick", "--limit", "1", "--quiet"]))
