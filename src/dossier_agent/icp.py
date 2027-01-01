"""Loads and validates icp.yaml, the one file that says who we sell to and why they buy.

The lead qualification agent uses the same file. DOSSIER_ICP_PATH points this
agent at another copy, which is how the two share one when they run together.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import config

SCHEMA_VERSION = "1.0"


def load(path: Path | None = None) -> dict:
    path = path or config.ICP_PATH
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if str(data.get("schema_version")) != SCHEMA_VERSION:
        raise ValueError(f"{path}: schema_version is {data.get('schema_version')!r}, expected {SCHEMA_VERSION!r}")
    for key in ("vendor", "firmographics", "personas", "pain_map"):
        if key not in data:
            raise ValueError(f"{path}: missing {key!r}")
    ids = [e["id"] for e in data["pain_map"]]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: duplicate pain_map ids")
    for entry in data["pain_map"]:
        missing = {"signal", "detect_in", "patterns", "persona", "pressure", "angle"} - entry.keys()
        if missing:
            raise ValueError(f"{path}: pain_map {entry['id']!r} is missing {sorted(missing)}")
        for pattern in entry["patterns"]:
            re.compile(pattern)
    return data


def industries(icp: dict) -> list[str]:
    return [i for tier in icp["firmographics"]["industries"].values() for i in tier]


def funding_stages(icp: dict) -> list[str]:
    return [s for group in icp["firmographics"]["funding_stage"].values() for s in group]
