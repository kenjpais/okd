"""Shared HTTP client for OKD/OCP release-controller APIs."""

from __future__ import annotations

import json
import re
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from typing import Any, Optional


def make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, Exception):
        pass
    return ctx


_CTX = make_ssl_context()


def fetch_json(url: str, timeout: int = 30) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "okd-insights/1.0"})
    try:
        with urllib.request.urlopen(req, context=_CTX, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        raise


def parse_created_date(created_str: str) -> Optional[date]:
    dt = parse_created_datetime(created_str)
    return dt.date() if dt else None


def parse_created_datetime(created_str: str) -> Optional[datetime]:
    if not created_str or str(created_str).startswith("0001"):
        return None
    try:
        return datetime.fromisoformat(str(created_str).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def usable_created(value: str) -> str:
    """Return the timestamp when it is a real date. Year 0001 is an empty time."""
    if not parse_created_date(value or ""):
        return ""
    text = str(value).replace("+00:00", "Z")
    if text.endswith("+0000"):
        text = text[:-5] + "Z"
    return text


# Controller created, then the release image created time, then the registry
# tag time, then a timestamp the release tooling put in the tag name.
DATE_SOURCE_ORDER = ("release-controller", "release-payload", "quay", "tag-name")


def choose_created(candidates: dict[str, str]) -> tuple[str, str]:
    for source in DATE_SOURCE_ORDER:
        chosen = usable_created(candidates.get(source) or "")
        if chosen:
            return chosen, source
    return "", ""


def created_from_name(name: str) -> str:
    """CI and nightly tags carry their build time, for example 2026-10-15-111300."""
    match = re.search(r"(20\d{2}-\d{2}-\d{2})-(\d{6})", name or "")
    if not match:
        return ""
    clock = match.group(2)
    return f"{match.group(1)}T{clock[0:2]}:{clock[2:4]}:{clock[4:6]}Z"


def publication_time_from_quay_tag(tag: dict) -> str:
    """Quay start_ts is when that tag was published."""
    raw = tag.get("start_ts")
    if not isinstance(raw, (int, float)) or raw <= 0:
        return ""
    return datetime.fromtimestamp(raw, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def quay_repository(pullspec: str) -> Optional[str]:
    if not pullspec or not pullspec.startswith("quay.io/"):
        return None
    body = pullspec.split("/", 1)[1].split("@", 1)[0]
    repository = body.split(":", 1)[0]
    if repository.count("/") != 1:
        return None
    return repository


_QUAY_TIMES: dict[str, dict[str, str]] = {}


def fetch_quay_publication_times(repository: str) -> dict[str, str]:
    """Map tag name to publication time for one Quay repository."""
    if repository in _QUAY_TIMES:
        return _QUAY_TIMES[repository]
    times: dict[str, str] = {}
    for page in range(1, 21):
        url = (
            f"https://quay.io/api/v1/repository/{repository}/tag/"
            f"?limit=100&page={page}&onlyActiveTags=true"
        )
        try:
            data = fetch_json(url, timeout=30)
        except Exception as exc:
            print(f"  Quay index {repository} page {page} failed: {exc}", file=sys.stderr)
            break
        for tag in data.get("tags") or []:
            iso = publication_time_from_quay_tag(tag)
            name = tag.get("name")
            if name and iso:
                times[name] = iso
        if not data.get("has_additional"):
            break
    _QUAY_TIMES[repository] = times
    print(f"  Quay {repository}: {len(times)} tag times", file=sys.stderr)
    return times


_PAYLOAD_FACTS: dict[str, dict] = {}


def read_payload_facts(pullspec: str) -> dict:
    """Read created time and version facts from the release image. No process cache."""
    facts: dict[str, str] = {}
    if not pullspec or not shutil.which("oc"):
        return facts
    try:
        result = subprocess.run(
            ["oc", "adm", "release", "info", pullspec, "-o", "json"],
            capture_output=True, text=True, timeout=60,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        print(f"  payload facts unavailable for {pullspec}: {exc}", file=sys.stderr)
        return facts
    if result.returncode != 0 or not result.stdout.strip():
        detail = (result.stderr or result.stdout or "oc adm release info failed").strip().splitlines()
        print(f"  payload facts unavailable for {pullspec}: {detail[-1][:200]}", file=sys.stderr)
        return facts
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return facts
    created = usable_created(((data.get("config") or {}).get("created") or ""))
    versions = data.get("displayVersions") or {}
    kubernetes = ((versions.get("kubernetes") or {}).get("Version") or "")
    coreos = ((versions.get("machine-os") or {}).get("Version") or "")
    if created:
        facts["created"] = created
    if kubernetes:
        facts["kubernetes"] = kubernetes if str(kubernetes).startswith("v") else f"v{kubernetes}"
    if coreos:
        facts["coreos"] = coreos
    return facts


def payload_facts_from_oc(pullspec: str) -> dict:
    """Read created time and version facts from the release image itself."""
    if not pullspec or not shutil.which("oc"):
        return {}
    if pullspec in _PAYLOAD_FACTS:
        return _PAYLOAD_FACTS[pullspec]
    facts = read_payload_facts(pullspec)
    _PAYLOAD_FACTS[pullspec] = facts
    return facts


def components_from_facts(facts: dict) -> list[dict]:
    components = []
    if facts.get("kubernetes"):
        components.append({"name": "Kubernetes", "version": facts["kubernetes"]})
    if facts.get("coreos"):
        components.append({"name": "CentOS Stream CoreOS", "version": facts["coreos"]})
    return components


def extract_jobs(detail: dict, key: str) -> dict:
    jobs = detail.get("results", {}).get(key, {}) or {}
    out = {}
    for jname, jdata in jobs.items():
        out[jname] = {
            "state": jdata.get("state", ""),
            "url": jdata.get("url", ""),
        }
    return out


def summarize_upgrades(upgrades_to: list) -> dict:
    successful = sum(u.get("Success", 0) for u in upgrades_to)
    failed = sum(u.get("Failure", 0) for u in upgrades_to)
    return {
        "unique_paths_observed": len(upgrades_to),
        "successful_runs": successful,
        "failed_runs": failed,
        "total_runs": successful + failed,
        # legacy aliases for older consumers
        "total_paths": len(upgrades_to),
        "total_successes": successful,
        "total_failures": failed,
    }


def release_record_from_detail(stream: str, tag: dict, detail: dict | None, error: str | None = None) -> dict:
    """Build one release record. A missing detail keeps the tag visible with no invented date."""
    name = tag.get("name", "")
    phase = tag.get("phase", "Unknown")
    base = {
        "name": name,
        "stream": stream,
        "phase": phase,
        "pullSpec": tag.get("pullSpec", ""),
        "anchor_only": False,
    }
    if detail is None:
        base.update({
            "created": "",
            "created_utc": "",
            "date_status": "unavailable",
            "error": error or "release detail unavailable",
            "blockingJobs": {},
            "informingJobs": {},
            "upgrades": summarize_upgrades([]),
            "upgradesTo_raw": [],
            "components": [],
            "imageChanges": {"new": 0, "rebuilt": 0, "updated": 0},
            "detail_ok": False,
            "upgrades_status": "unavailable",
        })
        return base

    created = (
        detail.get("changeLogJson", {}).get("to", {}).get("created", "")
        or tag.get("timestamp", "")
        or ""
    )
    upgrades_to = detail.get("upgradesTo", []) or []
    components = detail.get("changeLogJson", {}).get("components", []) or []
    base.update({
        "created": created,
        "created_utc": created,
        "date_status": "ok" if parse_created_date(created) else "unavailable",
        "promotedFrom": detail.get("changeLogJson", {}).get("to", {}).get("promotedFrom", ""),
        "digest": detail.get("changeLogJson", {}).get("to", {}).get("digest", ""),
        "blockingJobs": extract_jobs(detail, "blockingJobs"),
        "informingJobs": extract_jobs(detail, "informingJobs"),
        "upgrades": summarize_upgrades(upgrades_to),
        "upgradesTo_raw": upgrades_to,
        "components": components,
        "imageChanges": {
            "new": len(detail.get("changeLogJson", {}).get("newImages", []) or []),
            "rebuilt": len(detail.get("changeLogJson", {}).get("rebuiltImages", []) or []),
            "updated": len(detail.get("changeLogJson", {}).get("updatedImages", []) or []),
        },
        "detail_ok": True,
        "upgrades_status": "ok",
    })
    if error:
        base["error"] = error
        base["detail_ok"] = False
        base["upgrades_status"] = "unavailable"
        if not parse_created_date(base.get("created") or ""):
            base["date_status"] = "unavailable"
    return base


def select_window_and_anchor(
    records: list[dict],
    start_date: date,
    end_date: date,
    *,
    feeds_cadence: bool,
) -> list[dict]:
    """Keep in-window tags, undated tags, and at most one pre-window accepted anchor.

    The anchor is kept only for a cadence stream that has no accepted release inside
    the window. It starts the unfinished wait and is not an in-window release.
    """
    kept: list[dict] = []
    anchor = None
    anchor_dt = None
    accepted_in_window = False
    for rec in records:
        dt = parse_created_date(rec.get("created") or "")
        if dt is None:
            item = dict(rec)
            item["date_status"] = "unavailable"
            item["anchor_only"] = False
            kept.append(item)
            continue
        if dt < start_date:
            if rec.get("phase") == "Accepted" and (anchor_dt is None or dt > anchor_dt):
                anchor = dict(rec)
                anchor_dt = dt
            continue
        if dt > end_date:
            continue
        item = dict(rec)
        item["anchor_only"] = False
        item["date_status"] = "ok"
        kept.append(item)
        if rec.get("phase") == "Accepted":
            accepted_in_window = True
    if feeds_cadence and not accepted_in_window and anchor is not None:
        anchor["anchor_only"] = True
        anchor["date_status"] = "ok"
        kept.append(anchor)
    return kept


def _known_created(tag: dict, quay_times: dict[str, str]) -> tuple[str, str]:
    return choose_created({
        "quay": quay_times.get(tag.get("name") or "", ""),
        "tag-name": created_from_name(tag.get("name") or ""),
    })


def _index_quay_times(tags: list[dict]) -> dict[str, str]:
    times: dict[str, str] = {}
    repositories = []
    for tag in tags:
        if created_from_name(tag.get("name") or ""):
            continue
        repository = quay_repository(tag.get("pullSpec") or "")
        if repository and repository not in repositories:
            repositories.append(repository)
    for repository in repositories:
        times.update(fetch_quay_publication_times(repository))
    return times


def _window_tags(
    tags: list[dict],
    quay_times: dict[str, str],
    start_date: date,
    end_date: date,
    *,
    feeds_cadence: bool,
) -> list[tuple[dict, str, str, bool]]:
    """Pick in-window tags, undated tags, and one pre-window accepted anchor."""
    selected: list[tuple[dict, str, str, bool]] = []
    anchor = None
    anchor_dt = None
    anchor_created = ""
    anchor_source = ""
    accepted_in_window = False
    for tag in tags:
        created, source = _known_created(tag, quay_times)
        dt = parse_created_date(created)
        if dt is None:
            selected.append((tag, created, source, False))
            continue
        if dt < start_date:
            if tag.get("phase") == "Accepted" and feeds_cadence and (anchor_dt is None or dt > anchor_dt):
                anchor = tag
                anchor_dt = dt
                anchor_created = created
                anchor_source = source
            continue
        if dt > end_date:
            continue
        selected.append((tag, created, source, False))
        if tag.get("phase") == "Accepted":
            accepted_in_window = True
    if feeds_cadence and not accepted_in_window and anchor is not None:
        selected.append((anchor, anchor_created, anchor_source, True))
    return selected


def _fetch_detail(base_url: str, stream: str, name: str) -> tuple[dict | None, str | None]:
    url = f"{base_url}/api/v1/releasestream/{stream}/release/{name}"
    last_error = "release detail unavailable"
    for attempt in range(2):
        try:
            return fetch_json(url, timeout=20), None
        except Exception as exc:
            last_error = str(exc)
            if attempt == 0 and "500" in last_error:
                continue
            break
    return None, last_error


def _stamp_record(record: dict, created: str, source: str) -> dict:
    if usable_created(record.get("created") or ""):
        record["date_status"] = "ok"
        record.setdefault("date_source", "release-controller")
        return record
    if created and source:
        record["created"] = created
        record["created_utc"] = created
        record["date_status"] = "ok"
        record["date_source"] = source
    return record


def _apply_payload_facts(record: dict) -> dict:
    facts = payload_facts_from_oc(record.get("pullSpec") or "")
    if not facts:
        return record
    _stamp_record(record, facts.get("created") or "", "release-payload")
    if facts.get("created") and record.get("date_source") != "release-controller":
        # The image created time is the release controller's own timestamp.
        record["created"] = facts["created"]
        record["created_utc"] = facts["created"]
        record["date_status"] = "ok"
        record["date_source"] = "release-payload"
    if not record.get("components"):
        record["components"] = components_from_facts(facts)
    return record


def fetch_stream_releases(
    base_url: str,
    stream: str,
    start_date: date,
    end_date: date,
    *,
    feeds_cadence: bool = False,
    stop_early: bool = False,
    fetch_detail: bool = True,
    include_payload_facts: bool = False,
) -> tuple[list[dict], dict]:
    """Fetch releases for one stream. Returns (releases, coverage_meta).

    Dates come from the release controller when that detail has a real created
    time. Otherwise they come from the release image, the Quay tag, or the
    timestamp in a CI tag name. Detail is requested only for tags that those
    dates place in the window, plus one older accepted anchor on a cadence stream.
    """
    tags_url = f"{base_url}/api/v1/releasestream/{stream}/tags"
    coverage = {
        "stream": stream,
        "status": "ok",
        "error": None,
        "tags_seen": 0,
        "tags_in_window": 0,
    }
    try:
        tags_data = fetch_json(tags_url)
    except Exception as e:
        coverage["status"] = "unavailable"
        coverage["error"] = str(e)
        return [], coverage

    tags = tags_data.get("tags") or []
    coverage["tags_seen"] = len(tags)
    quay_times = _index_quay_times(tags)
    selected = _window_tags(
        tags, quay_times, start_date, end_date, feeds_cadence=feeds_cadence,
    )
    known_dates = sum(
        1 for tag in tags if parse_created_date(_known_created(tag, quay_times)[0])
    )
    # No publication times at all: walk newest-first and stop once a detail is old.
    if known_dates == 0 and tags and fetch_detail:
        fetched: list[dict] = []
        for tag in tags:
            detail, error = _fetch_detail(base_url, stream, tag.get("name", ""))
            record = release_record_from_detail(stream, tag, detail, error=error)
            fetched.append(record)
            if stop_early:
                dt = parse_created_date(record.get("created") or "")
                if dt and dt < start_date:
                    break
        results = select_window_and_anchor(
            fetched, start_date, end_date, feeds_cadence=feeds_cadence,
        )
        coverage["tags_in_window"] = sum(1 for r in results if not r.get("anchor_only"))
        return results, coverage

    results: list[dict] = []
    for tag, created, source, is_anchor in selected:
        if fetch_detail:
            detail, error = _fetch_detail(base_url, stream, tag.get("name", ""))
            record = release_record_from_detail(stream, tag, detail, error=error)
        else:
            # Tag list only — job/upgrade detail is not requested for this stream role.
            record = release_record_from_detail(stream, tag, None)
            record["error"] = None
            record["detail_ok"] = None
            record["detail_status"] = "skipped"
            record["upgrades_status"] = "skipped"
        _stamp_record(record, created, source)
        if include_payload_facts and not record.get("components"):
            _apply_payload_facts(record)
        record["anchor_only"] = is_anchor
        results.append(record)

    coverage["tags_in_window"] = sum(1 for r in results if not r.get("anchor_only"))
    return results, coverage
