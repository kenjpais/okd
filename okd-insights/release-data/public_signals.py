"""Public dates for lead time and the installer boot image.

Kubernetes publish times come from the GitHub release page.
The installer boot image dates come from commits to scos.json and the RHEL CoreOS files.
Stable release contents come from `oc adm release info` and are cached on disk.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from fetch_github_health import github_get
from lead_times import BOOT_FILES, boot_image_report, k8s_key
from release_client import (
    _PAYLOAD_FACTS,
    _index_quay_times,
    _known_created,
    components_from_facts,
    fetch_json,
    read_payload_facts,
)

INSTALLER_REPO = "openshift/installer"
K8S_REPO = "kubernetes/kubernetes"


def _token() -> str:
    return os.environ.get("GITHUB_TOKEN") or ""


def fetch_k8s_published(versions: list[str]) -> dict:
    published = {}
    errors = []
    keys = sorted({k8s_key(version) for version in versions if k8s_key(version) and k8s_key(version) != "unknown"})
    token = _token()
    for key in keys:
        url = f"https://api.github.com/repos/{K8S_REPO}/releases/tags/v{key}"
        try:
            data, _headers = github_get(url, token)
        except Exception as exc:
            errors.append(f"v{key}: {exc}")
            print(f"  Kubernetes publish time unavailable for v{key}: {exc}", file=sys.stderr)
            continue
        published_at = (data or {}).get("published_at") or ""
        if published_at:
            published[key] = published_at
            print(f"  Kubernetes v{key} published {published_at}", file=sys.stderr)
        else:
            errors.append(f"v{key}: GitHub release has no published_at")
    return {"published": published, "errors": errors}


def _boot_build(document: dict) -> str:
    architectures = document.get("architectures") or {}
    for name in ("x86_64", "amd64", "aarch64"):
        artifacts = ((architectures.get(name) or {}).get("artifacts") or {})
        for artifact in artifacts.values():
            if isinstance(artifact, dict) and artifact.get("release"):
                return artifact["release"]
    return ""


def fetch_boot_images(report_start: date, report_end: date) -> dict:
    token = _token()
    files = []
    try:
        for file_id, label, path in BOOT_FILES:
            commits_url = (
                f"https://api.github.com/repos/{INSTALLER_REPO}/commits"
                f"?path={path}&per_page=100"
            )
            commits, _headers = github_get(commits_url, token)
            dates = []
            for commit in commits or []:
                dates.append((((commit or {}).get("commit") or {}).get("committer") or {}).get("date") or "")
            document = fetch_json(f"https://raw.githubusercontent.com/{INSTALLER_REPO}/main/{path}")
            files.append({
                "id": file_id,
                "label": label,
                "path": path,
                "commits": [item for item in dates if item],
                "build": _boot_build(document if isinstance(document, dict) else {}),
            })
            print(f"  Boot image {path}: {len(files[-1]['commits'])} commits", file=sys.stderr)
    except Exception as exc:
        print(f"  Boot image history unavailable: {exc}", file=sys.stderr)
        return {
            "metric_id": "boot_image_update",
            "status": "unavailable",
            "reason": f"Installer boot image history could not be read: {exc}",
            "rows": [],
            "reading": "",
        }
    return boot_image_report(files, report_start, report_end)


def _history_record(stream: str, tag: dict, facts: dict, created_fallback: str) -> dict:
    components = components_from_facts(facts or {})
    return {
        "name": tag.get("name") or "",
        "stream": stream,
        "phase": tag.get("phase") or "Accepted",
        "pullSpec": tag.get("pullSpec") or "",
        "created": (facts or {}).get("created") or created_fallback or "",
        "components": components,
        "read_ok": bool(components),
        "history_only": True,
    }


def _load_cache(cache_path: str) -> dict:
    if not cache_path or not os.path.exists(cache_path):
        return {}
    try:
        with open(cache_path) as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_cache(cache_path: str, cache: dict):
    if not cache_path:
        return
    os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
    temporary = cache_path + ".tmp"
    with open(temporary, "w") as handle:
        json.dump(cache, handle, indent=2, sort_keys=True)
    os.replace(temporary, cache_path)


def collect_component_history(base_url: str, stream_ids: list[str], cache_path: str) -> tuple[list, dict]:
    """Read Kubernetes and CoreOS versions for every accepted stable tag."""
    if not shutil.which("oc"):
        return [], {
            "status": "unavailable",
            "reason": "oc is not installed, so the Kubernetes version and CoreOS build inside each release were not read.",
            "accepted_tags": 0,
            "read_tags": 0,
        }
    cache = _load_cache(cache_path)
    for pullspec, facts in _PAYLOAD_FACTS.items():
        if facts:
            cache.setdefault(pullspec, facts)

    ready = []
    pending = []
    accepted = 0
    for stream in stream_ids:
        tags_data = fetch_json(f"{base_url}/api/v1/releasestream/{stream}/tags")
        tags = (tags_data or {}).get("tags") or []
        quay_times = _index_quay_times(tags)
        for tag in tags:
            if tag.get("phase") != "Accepted":
                continue
            accepted += 1
            created, _source = _known_created(tag, quay_times)
            pullspec = tag.get("pullSpec") or ""
            cached = cache.get(pullspec) if pullspec else None
            if cached and (cached.get("kubernetes") or cached.get("coreos")):
                ready.append(_history_record(stream, tag, cached, created))
            else:
                pending.append((stream, tag, created))

    def _read(item):
        stream, tag, created = item
        facts = read_payload_facts(tag.get("pullSpec") or "")
        return stream, tag, created, facts

    if pending:
        print(f"  Reading {len(pending)} release images ({accepted - len(pending)} already cached)", file=sys.stderr)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for stream, tag, created, facts in pool.map(_read, pending):
                pullspec = tag.get("pullSpec") or ""
                if facts and pullspec:
                    cache[pullspec] = facts
                    _PAYLOAD_FACTS[pullspec] = facts
                ready.append(_history_record(stream, tag, facts, created))
                print(f"  {tag.get('name')}: {'read' if facts else 'unavailable'}", file=sys.stderr)

    _save_cache(cache_path, cache)
    read_tags = sum(1 for row in ready if row.get("read_ok"))
    if accepted and read_tags == accepted:
        status, reason = "ok", None
    elif read_tags:
        status, reason = "partial", f"Read {read_tags} of {accepted} accepted stable releases."
    else:
        status = "unavailable"
        reason = "No accepted stable release image could be read."
    print(f"  Component history: {read_tags}/{accepted} accepted releases", file=sys.stderr)
    return ready, {
        "status": status,
        "reason": reason,
        "accepted_tags": accepted,
        "read_tags": read_tags,
    }


def _versions_in(doc: dict, history: list) -> list[str]:
    versions = []
    rows = list(history)
    for stream in (doc.get("streams") or {}).values():
        rows.extend(stream.get("releases") or [])
    rows.extend(doc.get("releases") or [])
    for row in rows:
        for component in row.get("components") or []:
            if component.get("name") == "Kubernetes" and component.get("version"):
                versions.append(component["version"])
    return versions


def attach_public_signals(doc: dict, stream_ids: list[str], base_url: str, start: date, end: date, cache_path: str):
    """Add component history, Kubernetes publish times, and boot-image dates to a release document."""
    try:
        history, scan = collect_component_history(base_url, stream_ids, cache_path)
    except Exception as exc:
        history, scan = [], {
            "status": "unavailable",
            "reason": f"Stable release contents could not be read: {exc}",
            "accepted_tags": 0,
            "read_tags": 0,
        }
        print(f"  Component history unavailable: {exc}", file=sys.stderr)
    doc["component_history"] = history
    doc["component_scan"] = scan
    try:
        published = fetch_k8s_published(_versions_in(doc, history))
    except Exception as exc:
        published = {"published": {}, "errors": [str(exc)]}
        print(f"  Kubernetes publish times unavailable: {exc}", file=sys.stderr)
    doc["k8s_published"] = published["published"]
    if published["errors"]:
        doc["k8s_published_errors"] = published["errors"]
    doc["boot_images"] = fetch_boot_images(start, end)
