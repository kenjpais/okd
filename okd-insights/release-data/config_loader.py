"""Load YAML config files next to the scripts."""

from __future__ import annotations

import os
from typing import Any

import yaml

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def load_yaml(name: str, default: Any = None) -> Any:
    path = name if os.path.isabs(name) else os.path.join(SCRIPT_DIR, name)
    if not os.path.exists(path):
        return default if default is not None else {}
    with open(path) as f:
        data = yaml.safe_load(f)
    return data if data is not None else (default if default is not None else {})


def load_metric_definitions() -> dict:
    return load_yaml("metric_definitions.yaml", {})


def load_overrides() -> list:
    return (load_yaml("release_overrides.yaml", {}) or {}).get("overrides") or []


def load_exceptions() -> list:
    return (load_yaml("release_exceptions.yaml", {}) or {}).get("exceptions") or []


def load_scos_events() -> list:
    return (load_yaml("scos_events.yaml", {}) or {}).get("events") or []


def load_jira_approvals() -> list:
    return (load_yaml("jira_link_approvals.yaml", {}) or {}).get("approvals") or []
