"""Load JSON inputs and compute all derived OKD insights metrics."""

from __future__ import annotations

import json
import math
import re
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from config_loader import (
    load_exceptions,
    load_metric_definitions,
    load_overrides,
    load_scos_events,
)
from fetch_github_health import build_quarter_insights, summarize_issue_activity
from lead_times import rebase_lead_time, scos_lead_time
from validate_data import validate_report_inputs

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTH_FULL = ["January", "February", "March", "April", "May", "June",
              "July", "August", "September", "October", "November", "December"]

CLASS_ORDER = [
    "regular_stable", "patch", "minor", "hotfix",
    "exceptional_rebuild", "candidate", "release_candidate", "rejected", "unknown",
]
# Accepted stable (aggregate outcome) = Accepted + these classes.
# "regular_stable" remains the ordinary ongoing subtype; "minor" is new-line-start.
CADENCE_CLASSES = {"regular_stable", "patch", "minor"}
ACCEPTED_STABLE_CLASSES = CADENCE_CLASSES
TELEMETRY_STALE_DAYS = 35


def is_accepted_stable(release: dict) -> bool:
    """Accepted stable release: Accepted phase and regular_stable, minor, or patch."""
    return (
        release.get("phase") == "Accepted"
        and release.get("release_class") in ACCEPTED_STABLE_CLASSES
    )


def utc_today() -> date:
    """Calendar date in UTC — report windows must not follow the local timezone."""
    return datetime.now(timezone.utc).date()


def telemetry_age_days(snapshot_at: str | date | None, as_of: date | None = None) -> int | None:
    """Days between telemetry snapshot_at and as_of (UTC today by default)."""
    if snapshot_at is None or snapshot_at == "":
        return None
    if isinstance(snapshot_at, date) and not isinstance(snapshot_at, datetime):
        snap = snapshot_at
    else:
        text = str(snapshot_at)[:10]
        try:
            snap = date.fromisoformat(text)
        except ValueError:
            return None
    end = as_of or utc_today()
    return (end - snap).days


def telemetry_is_stale(snapshot_at: str | date | None, as_of: date | None = None) -> bool:
    """True when snapshot is older than TELEMETRY_STALE_DAYS, or missing/unparseable."""
    age = telemetry_age_days(snapshot_at, as_of=as_of)
    if age is None:
        return True
    return age > TELEMETRY_STALE_DAYS


def fetch_start_covering_previous_quarter(report_start: date, report_end: date) -> date:
    """Earliest fetch day so Summary previous-quarter tiles are not truncated."""
    pq_start, _pq_end, _label = previous_calendar_quarter(report_end)
    return min(report_start, pq_start)


def load_and_compute(
    okd_path: str,
    telemetry_path: str | None = None,
    github_path: str | None = None,
):
    raw_okd = _load_json(okd_path)
    raw_telemetry = _load_json(telemetry_path) if telemetry_path else None
    raw_github = _load_json(github_path) if github_path else None

    streams_map, stable_raw, coverage, provenance = _normalize_okd_doc(raw_okd)

    overrides = load_overrides()
    exceptions = load_exceptions()
    scos_events = load_scos_events()
    definitions = load_metric_definitions()

    report_start_hint = None
    if provenance.get("report_start_utc"):
        try:
            report_start_hint = date.fromisoformat(str(provenance["report_start_utc"])[:10])
        except ValueError:
            report_start_hint = None

    stream_stats = {}
    for sid, sdata in streams_map.items():
        enriched = _apply_classification(
            _enrich_releases(sdata.get("releases") or [], is_okd=True, stream=sid),
            overrides,
        )
        if report_start_hint is not None:
            _mark_prior_context(enriched, report_start_hint)
        visible = [
            r for r in enriched
            if not r.get("anchor_only") and not r.get("prior_context")
        ]
        stream_stats[sid] = {
            "stream": sid,
            "role": sdata.get("role", "unknown"),
            "feeds_cadence": bool(sdata.get("feeds_cadence")),
            "feeds_counts": bool(sdata.get("feeds_counts")),
            "coverage": sdata.get("coverage") or {},
            "releases": visible,
            "prior_context": [r for r in enriched if r.get("prior_context")],
            "anchors": [r for r in enriched if r.get("anchor_only")],
            "summary": _compute_summary(visible),
            "job_matrix": _compute_job_matrix(visible),
            "acceptance": _compute_acceptance(visible),
        }

    cadence_parts = [s for s in stream_stats.values() if s["feeds_cadence"]]
    okd_releases = []
    prior_context = []
    anchors = []
    for s in cadence_parts:
        okd_releases.extend(s["releases"])
        prior_context.extend(s.get("prior_context") or [])
        anchors.extend(s["anchors"])
    if not cadence_parts and stable_raw:
        okd_releases = _apply_classification(
            _enrich_releases(stable_raw, is_okd=True), overrides,
        )
        if report_start_hint is not None:
            _mark_prior_context(okd_releases, report_start_hint)
            prior_context = [r for r in okd_releases if r.get("prior_context")]
            okd_releases = [r for r in okd_releases if not r.get("prior_context")]

    _attach_per_stream_cadence(okd_releases)

    date_range = _compute_date_range(okd_releases + prior_context, provenance)
    okd_summary = _compute_summary(okd_releases)
    okd_cadence = _compute_cadence_by_version(okd_releases)
    okd_monthly = _compute_monthly(okd_releases)
    release_counts = _compute_release_counts(okd_releases)
    predictability = _compute_predictability(okd_releases, exceptions)
    history_raw = raw_okd.get("component_history") if isinstance(raw_okd, dict) else None
    history = _apply_classification(_enrich_releases(history_raw, is_okd=True), overrides) if history_raw else []
    scan = raw_okd.get("component_scan") if isinstance(raw_okd, dict) else {}
    published = (raw_okd.get("k8s_published") if isinstance(raw_okd, dict) else None) or {}
    lead_releases = history or (okd_releases + prior_context + anchors)
    scan_complete = (scan or {}).get("status") == "ok"
    # Kubernetes ready dates come from GitHub publish times only (no rebase_events.yaml).
    rebase_lead = _finish_lead(_compute_rebase_lead_times(lead_releases, [], published, scan_complete))
    scos_lead = _finish_lead(_compute_scos_lead_times(lead_releases, scos_events, scan_complete))
    boot_images = (raw_okd.get("boot_images") if isinstance(raw_okd, dict) else None) or {
        "metric_id": "boot_image_update",
        "status": "unavailable",
        "reason": "Installer boot image history has not been fetched.",
        "rows": [],
        "reading": "",
    }

    telemetry = _parse_telemetry(raw_telemetry) if raw_telemetry else None
    github = _parse_github(raw_github) if raw_github else None

    start = date.fromisoformat(date_range["start"])
    end = date.fromisoformat(date_range["end"])
    line_status = build_line_status(okd_releases + prior_context + anchors, end, exceptions)
    fetch_start = None
    if provenance.get("fetch_start_utc"):
        try:
            fetch_start = date.fromisoformat(str(provenance["fetch_start_utc"])[:10])
        except ValueError:
            fetch_start = None
    cadence_fetch_failed = any(
        (s.get("coverage") or {}).get("status") == "unavailable"
        for s in cadence_parts
    )
    executive = _compute_executive_last_quarter(
        okd_releases + prior_context,
        end,
        report_start=start,
        fetch_start=fetch_start,
        stream_fetch_failed=cadence_fetch_failed,
    )
    data_quality = validate_report_inputs(
        raw_okd if isinstance(raw_okd, dict) else None,
        okd_releases,
        start,
        end,
    )

    stream_acceptance = []
    for sid, s in stream_stats.items():
        visible = s["releases"]
        # detail_ok is False only when a requested detail fetch failed.
        # None/skipped means this stream role does not collect job detail.
        failed = [r for r in visible if r.get("detail_ok") is False]
        skipped = [r for r in visible if r.get("detail_status") == "skipped" or r.get("detail_ok") is None]
        errors = [r.get("error") for r in failed if r.get("error")]
        stream_acceptance.append({
            "stream": sid,
            "role": s["role"],
            "status": (s.get("coverage") or {}).get("status", "ok"),
            "error": (s.get("coverage") or {}).get("error"),
            **s["acceptance"],
            "job_matrix": s["job_matrix"],
            "total_releases": len(visible),
            "tags_seen": (s.get("coverage") or {}).get("tags_seen"),
            "tags_in_window": (s.get("coverage") or {}).get("tags_in_window"),
            "detail_failed": len(failed),
            "detail_skipped": len(skipped) > 0 and len(failed) == 0,
            "detail_error": errors[0] if errors else None,
        })

    source_health = build_source_health(stream_acceptance, okd_releases, github, telemetry)

    return {
        "provenance": provenance,
        "date_range": date_range,
        "okd_releases": okd_releases,
        "okd_summary": okd_summary,
        "executive": executive,
        "okd_cadence": okd_cadence,
        "okd_monthly": okd_monthly,
        "release_counts": release_counts,
        "predictability": predictability,
        "line_status": line_status,
        "rebase_lead": rebase_lead,
        "scos_lead": scos_lead,
        "boot_images": boot_images,
        "stream_acceptance": stream_acceptance,
        "source_health": source_health,
        "stream_coverage": coverage,
        "accepted_stable_count": sum(1 for r in okd_releases if is_accepted_stable(r)),
        "telemetry": telemetry,
        "github": github,
        "data_quality": data_quality,
        "metric_definitions": definitions.get("definitions") or [],
        "dictionary_meta": {
            "timezone_display": definitions.get("timezone_display") or "UTC",
            "percentile_method": definitions.get("percentile_method") or "nearest-rank",
        },
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _load_json(path: Optional[str]):
    if not path:
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _normalize_okd_doc(raw):
    """Accept schema v2 multi-stream docs or legacy flat list."""
    coverage = []
    provenance = {
        "schema_version": 1,
        "stable_stream": "4-scos-stable",
        "generated_at_utc": None,
        "report_start_utc": None,
        "report_end_utc": None,
        "fetch_start_utc": None,
        "source": None,
    }
    if isinstance(raw, list):
        return (
            {"4-scos-stable": {
                "stream": "4-scos-stable",
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "releases": raw,
                "coverage": {"status": "ok", "stream": "4-scos-stable"},
            }},
            raw,
            coverage,
            provenance,
        )

    if not isinstance(raw, dict):
        return {}, [], coverage, provenance

    provenance.update({
        "schema_version": raw.get("schema_version", 2),
        "stable_stream": raw.get("stable_stream", "4-scos-stable"),
        "generated_at_utc": raw.get("generated_at_utc"),
        "report_start_utc": raw.get("report_start_utc"),
        "report_end_utc": raw.get("report_end_utc"),
        "fetch_start_utc": raw.get("fetch_start_utc"),
        "source": raw.get("source"),
    })
    coverage = raw.get("coverage") or []
    streams = raw.get("streams") or {}
    stable_raw = raw.get("releases") or []
    if not streams and stable_raw:
        streams = {
            provenance["stable_stream"]: {
                "stream": provenance["stable_stream"],
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "releases": stable_raw,
                "coverage": {"status": "ok"},
            }
        }
    return streams, stable_raw, coverage, provenance


def _parse_date(created_str: str) -> Optional[date]:
    if not created_str or str(created_str).startswith("0001"):
        return None
    try:
        return datetime.fromisoformat(str(created_str).replace("Z", "+00:00")).date()
    except (ValueError, TypeError):
        return None


def _extract_version(name: str) -> str:
    m = re.match(r"(\d+\.\d+)", name)
    return m.group(1) if m else "unknown"


def _shorten_name(name: str) -> str:
    m = re.match(r"(\d+\.\d+)\.0-okd-scos\.(\d+)", name)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    return name


def _extract_k8s_version(components):
    for c in components:
        if c.get("name") == "Kubernetes":
            return c.get("version", "unknown")
    return "unknown"


def _extract_coreos_build(components):
    for c in components:
        if c.get("name", "").startswith("CentOS Stream CoreOS"):
            return c.get("version") or "unknown"
    return "unknown"


def _classify_release(name: str, phase: str, overrides: list) -> str:
    for o in overrides:
        if o.get("name") == name and o.get("class"):
            return o["class"]
    if phase == "Rejected":
        return "rejected"
    lower = name.lower()
    if "-rc" in lower or re.search(r"\.rc\d*", lower):
        return "release_candidate"
    if "ec." in lower or "-ec" in lower:
        return "candidate"
    if "hotfix" in lower or ".hotfix" in lower:
        return "hotfix"
    if "rebuild" in lower or "exceptional" in lower:
        return "exceptional_rebuild"
    # minor: first .0-okd-scos.0 style often marks a minor; keep conservative
    if re.match(r"\d+\.\d+\.0-okd-scos\.0$", name):
        return "minor"
    if phase == "Accepted":
        return "regular_stable"
    return "unknown"


def _apply_classification(releases, overrides):
    for r in releases:
        r["release_class"] = _classify_release(r["name"], r["phase"], overrides)
    return releases


def _enrich_releases(raw, is_okd=True, stream=None):
    releases = []
    for r in raw:
        if not r.get("name"):
            continue
        dt = _parse_date(r.get("created", "") or r.get("created_utc", ""))
        date_status = r.get("date_status") or ("ok" if dt else "unavailable")
        components = r.get("components", []) or []
        upgrades = r.get("upgrades") or {
            "unique_paths_observed": 0, "successful_runs": 0,
            "failed_runs": 0, "total_runs": 0,
            "total_paths": 0, "total_successes": 0, "total_failures": 0,
        }
        # Normalize upgrade keys
        if "unique_paths_observed" not in upgrades and "total_paths" in upgrades:
            upgrades = {
                "unique_paths_observed": upgrades.get("total_paths", 0),
                "successful_runs": upgrades.get("total_successes", 0),
                "failed_runs": upgrades.get("total_failures", 0),
                "total_runs": upgrades.get("total_successes", 0) + upgrades.get("total_failures", 0),
                "total_paths": upgrades.get("total_paths", 0),
                "total_successes": upgrades.get("total_successes", 0),
                "total_failures": upgrades.get("total_failures", 0),
            }
        releases.append({
            "name": r["name"],
            "short_name": _shorten_name(r["name"]) if is_okd else r["name"],
            "stream": stream or r.get("stream"),
            "phase": r.get("phase", "Unknown"),
            "created": dt.isoformat() if dt else "",
            "created_date": dt,
            "date_status": date_status,
            "anchor_only": bool(r.get("anchor_only")),
            "prior_context": bool(r.get("prior_context")),
            "error": r.get("error"),
            "date_source": r.get("date_source"),
            "detail_ok": r.get("detail_ok", True),
            "detail_status": r.get("detail_status"),
            "read_ok": r.get("read_ok", True),
            "upgrades_status": r.get("upgrades_status") or "ok",
            "version": _extract_version(r["name"]),
            "k8s_version": _extract_k8s_version(components) if is_okd else "N/A",
            "coreos_build": _extract_coreos_build(components) if is_okd else "N/A",
            "image_changes": r.get("imageChanges", {"new": 0, "rebuilt": 0, "updated": 0}),
            "upgrades": upgrades,
            "blocking_jobs": r.get("blockingJobs", {}),
            "informing_jobs": r.get("informingJobs", {}),
            "release_class": r.get("release_class", "unknown"),
            "cadence_days": None,
            "stream_cadence_days": None,
        })

    releases.sort(key=lambda r: (r["created_date"] is None, r["created_date"] or date.min))
    return releases


def _attach_per_stream_cadence(releases):
    """Cadence between consecutive shipped releases within the same minor version.

    Includes regular_stable, patch, and minor (stream start). Excludes candidates,
    hotfixes, and exceptional rebuilds from the predictability series.
    """
    by_ver: dict[str, list] = defaultdict(list)
    for r in releases:
        if (
            r.get("release_class") in CADENCE_CLASSES
            and r["phase"] == "Accepted"
            and r.get("created_date")
            and not r.get("anchor_only")
            and not r.get("prior_context")
        ):
            by_ver[r["version"]].append(r)
    for ver, rels in by_ver.items():
        rels.sort(key=lambda r: r["created_date"])
        for i, r in enumerate(rels):
            if i == 0:
                r["stream_cadence_days"] = None
            else:
                r["stream_cadence_days"] = (r["created_date"] - rels[i - 1]["created_date"]).days
            r["cadence_days"] = r["stream_cadence_days"]


def nearest_rank_percentile(values: list[float], p: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    rank = max(1, int(math.ceil(p / 100.0 * n)))
    return ordered[rank - 1]


def _percentile_block(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50": nearest_rank_percentile(values, 50),
        "p75": nearest_rank_percentile(values, 75),
        "p90": nearest_rank_percentile(values, 90),
        "mean": round(statistics.mean(values), 1) if values else None,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "values": values,
    }


def _month_end(day: date) -> date:
    if day.month == 12:
        return date(day.year, 12, 31)
    return date(day.year, day.month + 1, 1) - timedelta(days=1)


def _compute_date_range(releases, provenance=None):
    provenance = provenance or {}
    if provenance.get("report_start_utc") and provenance.get("report_end_utc"):
        start = date.fromisoformat(str(provenance["report_start_utc"])[:10])
        end = date.fromisoformat(str(provenance["report_end_utc"])[:10])
    elif releases:
        dates = [r["created_date"] for r in releases if r.get("created_date")]
        if not dates:
            today = utc_today()
            start, end = date(today.year, 1, 1), today
        else:
            start, end = min(dates), max(dates)
    else:
        today = utc_today()
        start, end = date(today.year, 1, 1), today

    start_month = MONTH_NAMES[start.month - 1]
    end_month = MONTH_NAMES[end.month - 1]
    start_full = MONTH_FULL[start.month - 1]
    end_full = MONTH_FULL[end.month - 1]
    # Include the day when the window does not cover a whole month-end span.
    precise = start.day != 1 or end != _month_end(end)
    if start.year == end.year:
        if start.month == end.month:
            label = f"{start_month} {start.year}" if not precise else f"{start_month} {start.day}–{end.day}, {start.year}"
            long_label = (
                f"{start_full} {start.year}"
                if not precise
                else f"{start_full} {start.day} – {end_full} {end.day}, {start.year}"
            )
        else:
            label = f"{start_month}–{end_month} {start.year}"
            long_label = (
                f"{start_full} – {end_full} {start.year}"
                if not precise
                else f"{start_full} {start.day} – {end_full} {end.day}, {start.year}"
            )
    else:
        label = f"{start_month} {start.year}–{end_month} {end.year}"
        long_label = (
            f"{start_full} {start.year} – {end_full} {end.year}"
            if not precise
            else f"{start_full} {start.day}, {start.year} – {end_full} {end.day}, {end.year}"
        )

    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "label": label,
        "long_label": long_label,
    }


def _compute_summary(releases):
    total = len(releases)
    accepted = sum(1 for r in releases if r["phase"] == "Accepted")
    rejected = sum(1 for r in releases if r["phase"] == "Rejected")
    versions = sorted(set(r["version"] for r in releases))
    denom = accepted + rejected
    rate = round(accepted / denom * 100, 1) if denom else None
    return {
        "total": total,
        "accepted": accepted,
        "rejected": rejected,
        "acceptance_rate": rate,
        "acceptance_denominator": denom,
        "versions_shipped": versions,
        "metric_id": "acceptance_rate",
    }


def previous_calendar_quarter(day: date) -> tuple[date, date, str]:
    """Inclusive start/end and label for the calendar quarter before the one containing day."""
    this_q = (day.month - 1) // 3
    if this_q == 0:
        year = day.year - 1
        q = 3
    else:
        year = day.year
        q = this_q - 1
    start = date(year, q * 3 + 1, 1)
    if q == 3:
        end = date(year, 12, 31)
    else:
        end = date(year, (q + 1) * 3 + 1, 1) - timedelta(days=1)
    return start, end, f"Q{q + 1} {year}"


def _mark_prior_context(releases: list[dict], report_start: date) -> None:
    """Tag fetch-backfill releases that fall before the display report window."""
    for r in releases:
        if (
            r.get("created_date")
            and r["created_date"] < report_start
            and not r.get("anchor_only")
        ):
            r["prior_context"] = True


def _compute_executive_last_quarter(
    releases: list[dict],
    report_end: date,
    report_start: date | None = None,
    fetch_start: date | None = None,
    stream_fetch_failed: bool = False,
) -> dict:
    """Summary acceptance tiles use the previous calendar quarter (~3 months)."""
    start, end, label = previous_calendar_quarter(report_end)
    windowed = [
        r for r in releases
        if r.get("created_date") and start <= r["created_date"] <= end
    ]
    summary = _compute_summary(windowed)
    accepted_rows = [r for r in windowed if is_accepted_stable(r)]
    by_line: dict[str, int] = defaultdict(int)
    new_line_starts = 0
    for r in accepted_rows:
        by_line[str(r.get("version") or "unknown")] += 1
        if r.get("release_class") == "minor":
            new_line_starts += 1
    breakdown = [
        {"version": ver, "count": by_line[ver]}
        for ver in sorted(by_line.keys(), key=version_key)
    ]
    # Incomplete when a cadence stream failed to list tags, or when the fetch /
    # legacy data did not cover the full previous quarter (including partial
    # overlap where only the tail of the quarter is present).
    needs_prior = report_start is not None and start < report_start
    if stream_fetch_failed:
        incomplete = True
    elif fetch_start is not None:
        incomplete = fetch_start > start
    elif needs_prior:
        prefix = [
            r for r in releases
            if r.get("created_date") and start <= r["created_date"] < report_start
        ]
        incomplete = not prefix
    else:
        incomplete = False
    return {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "window_label": label,
        "acceptance_rate": summary["acceptance_rate"],
        "accepted": summary["accepted"],
        "rejected": summary["rejected"],
        "accepted_stable_count": len(accepted_rows),
        "accepted_stable_breakdown": breakdown,
        "accepted_stable_new_line_starts": new_line_starts,
        "coverage_incomplete": incomplete,
        "metric_id": "accepted_stable_release",
    }


def _compute_acceptance(releases):
    s = _compute_summary(releases)
    return {
        "accepted": s["accepted"],
        "rejected": s["rejected"],
        "other": s["total"] - s["accepted"] - s["rejected"],
        "acceptance_rate": s["acceptance_rate"],
        "denominator": s["acceptance_denominator"],
        "metric_id": "acceptance_rate",
        "note": "Accepted / (Accepted + Rejected); not a first-pass candidate quality score.",
    }


def _compute_job_matrix(releases):
    """Aggregate blocking + informing job outcomes across releases."""
    matrix: dict[str, dict] = {}
    for kind, field in (("blocking", "blocking_jobs"), ("informing", "informing_jobs")):
        for r in releases:
            for jname, jdata in (r.get(field) or {}).items():
                key = f"{kind}:{jname}"
                entry = matrix.setdefault(key, {
                    "job": jname,
                    "kind": kind,
                    "succeeded": 0,
                    "failed": 0,
                    "unknown": 0,
                    "sample_urls": [],
                })
                state = (jdata or {}).get("state", "")
                if state == "Succeeded":
                    entry["succeeded"] += 1
                elif state == "Failed":
                    entry["failed"] += 1
                else:
                    entry["unknown"] += 1
                url = (jdata or {}).get("url")
                if url and len(entry["sample_urls"]) < 3:
                    entry["sample_urls"].append(url)
    return {
        "metric_id": "job_results",
        "jobs": sorted(matrix.values(), key=lambda j: (j["kind"], j["job"])),
    }


def _compute_cadence_by_version(releases):
    by_ver: dict[str, list] = defaultdict(list)
    for r in releases:
        if r.get("stream_cadence_days") is not None:
            by_ver[r["version"]].append(r["stream_cadence_days"])

    per_stream = []
    all_gaps = []
    for ver in sorted(by_ver.keys()):
        gaps = by_ver[ver]
        all_gaps.extend(gaps)
        block = _percentile_block(gaps)
        within_target = sum(1 for g in gaps if g <= 10)
        over_15 = sum(1 for g in gaps if g > 15)
        per_stream.append({
            "version": ver,
            **block,
            "pct_le_10": round(within_target / len(gaps) * 100, 1) if gaps else None,
            # Legacy alias kept for older callers/tests during transition.
            "pct_within_7_10": round(within_target / len(gaps) * 100, 1) if gaps else None,
            "gaps_over_15": over_15,
            "metric_id": "release_gap_days",
        })

    overall = _percentile_block(all_gaps)
    # legacy aliases used by older charts
    return {
        "per_stream": per_stream,
        "overall": overall,
        "avg": overall["mean"] or 0,
        "median": overall["p50"] or 0,
        "min": overall["min"] or 0,
        "max": overall["max"] or 0,
        "values": all_gaps,
        "metric_id": "release_gap_days",
    }


def _compute_release_counts(releases):
    counts = {c: 0 for c in CLASS_ORDER}
    for r in releases:
        cls = r.get("release_class", "unknown")
        if cls not in counts:
            counts[cls] = 0
        counts[cls] += 1
    rows = [{"class": c, "count": counts.get(c, 0)} for c in CLASS_ORDER if counts.get(c, 0) or c in (
        "regular_stable", "minor", "hotfix", "exceptional_rebuild", "patch", "rejected"
    )]
    # Always show the leadership-facing classes
    for required in ("regular_stable", "minor", "hotfix", "exceptional_rebuild"):
        if not any(r["class"] == required for r in rows):
            rows.append({"class": required, "count": 0})
    # Stable order
    order_index = {c: i for i, c in enumerate(CLASS_ORDER)}
    rows.sort(key=lambda r: order_index.get(r["class"], 99))
    return {"metric_id": "release_counts_by_class", "rows": rows, "total": len(releases)}


def _compute_predictability(releases, exceptions):
    gaps = []
    for r in releases:
        if r.get("stream_cadence_days") is None:
            continue
        gaps.append({
            "version": r["version"],
            "release": r["name"],
            "gap_days": r["stream_cadence_days"],
            "date": r["created"],
            "over_15": r["stream_cadence_days"] > 15,
        })

    annotated = []
    for g in gaps:
        reason = None
        owner = None
        source_url = None
        gap_day = str(g.get("date") or "")[:10]
        for ex in exceptions:
            if ex.get("stream_version") and ex["stream_version"] != g["version"]:
                continue
            # Predictability Note needs an explicit gap_end (or start+end range).
            # gap_start alone is a line-stop marker for line_status, not a finished-gap note.
            start = str(ex.get("gap_start") or "")[:10] or None
            end = str(ex.get("gap_end") or "")[:10] or None
            if not end or not gap_day:
                continue
            if start and not (start <= gap_day <= end):
                continue
            if not start and end != gap_day:
                continue
            reason = ex.get("reason")
            owner = ex.get("owner")
            source_url = ex.get("source_url")
            break
        annotated.append({**g, "delay_reason": reason, "owner": owner, "source_url": source_url})

    over = [g for g in annotated if g["over_15"]]
    return {
        "metric_id": "release_gap_days",
        "all_gaps": annotated,
        "gaps_over_15": over,
        "exception_ledger": exceptions,
        "unexplained_over_15": [g for g in over if not g["delay_reason"]],
    }


def version_key(version: str) -> tuple:
    """Numeric version order. 4.9 sorts before 4.22, and 4.22 before 5.0."""
    parts = str(version).split(".")
    nums = []
    for part in parts:
        if not part.isdigit():
            break
        nums.append(int(part))
    return tuple(nums) if nums else (10**9,)


def _line_members(releases: list[dict]) -> dict[str, dict]:
    """Accepted cadence-class releases grouped by minor line."""
    lines: dict[str, dict] = {}
    for r in releases:
        if r.get("phase") != "Accepted" or r.get("release_class") not in CADENCE_CLASSES:
            continue
        bucket = lines.setdefault(r["version"], {"dated": [], "undated": []})
        if r.get("created_date") and not r.get("anchor_only"):
            bucket["dated"].append(r)
        elif r.get("created_date") and r.get("anchor_only"):
            bucket["dated"].append(r)
        else:
            bucket["undated"].append(r)
    return lines


def _finished_gaps(members: list[dict]) -> list[int]:
    in_window = [
        r for r in members
        if not r.get("anchor_only")
        and not r.get("prior_context")
        and r.get("created_date")
    ]
    in_window.sort(key=lambda r: r["created_date"])
    gaps = []
    for i in range(1, len(in_window)):
        gaps.append((in_window[i]["created_date"] - in_window[i - 1]["created_date"]).days)
    return gaps


def _written_line_reason(version: str, last_date: date | None, exceptions: list) -> dict | None:
    for ex in exceptions:
        if ex.get("stream_version") != version or not ex.get("reason"):
            continue
        start = ex.get("gap_start")
        if start and last_date and last_date < date.fromisoformat(str(start)[:10]):
            continue
        if start and last_date is None:
            continue
        return ex
    return None


def _detail_api_outage_note(missing: list[dict]) -> str:
    """Explain a detail-API miss. HTTP 500 is the shared release-controller crash."""
    errors = [str(item.get("error") or "") for item in missing]
    http_500 = bool(errors) and all("500" in err for err in errors)
    if not http_500:
        return (
            "Accepted or rejected still comes from the tag list. "
            "A missing upgrade count is left blank. It is not shown as zero tests."
        )
    return (
        "Accepted or rejected still comes from the tag list. "
        "Upgrade pass and fail counts are unavailable from this JSON API and remain on each release's browser page. "
        "The same HTTP 500 was returned for releases outside this window, including "
        "5.0.0-okd-scos.0, 4.19.0-okd-scos.15, 4.22.0-okd-scos.10, and 5-scos-next, "
        "so the gap is not limited to these stable releases. "
        "release-controller-api-okd runs out of threads and aborts (pthread_create failed) "
        "while running oc adm release info --changelog. "
        "The HTTP error names that failure while listing machine-OS streams."
    )


def build_source_health(
    stream_acceptance: list[dict],
    releases: list[dict],
    github: dict | None,
    telemetry: dict | None,
) -> list[dict]:
    """One status per source, so a failed read in one place does not speak for the others."""
    failed_streams = [s for s in stream_acceptance if s.get("status") == "unavailable"]
    if not stream_acceptance and not releases:
        release_status = "unavailable"
        release_detail = "The release list was not loaded."
    elif failed_streams:
        names = ", ".join(s.get("stream") or "" for s in failed_streams[:4])
        extra = "" if len(failed_streams) <= 4 else f", and {len(failed_streams) - 4} more"
        noun = "stream" if len(failed_streams) == 1 else "streams"
        release_status = "incomplete"
        release_detail = (
            f"The release list loaded, but {len(failed_streams)} {noun} could not be read: "
            f"{names}{extra}."
        )
    else:
        release_status = "ready"
        release_detail = (
            "The release list loaded. Accepted or rejected comes from this list, "
            "including when upgrade tests were not read."
        )

    checked = [r for r in releases if not r.get("anchor_only")]
    missing = [r for r in checked if r.get("upgrades_status") == "unavailable"]
    if not checked:
        upgrade_status = "unavailable"
        upgrade_detail = "No stable releases are in this window, so there are no upgrade-test results to show."
    elif len(missing) == len(checked):
        upgrade_status = "unavailable"
        noun = "release" if len(missing) == 1 else "releases"
        upgrade_detail = (
            f"The release detail API failed for {len(missing)} stable {noun} in this window. "
            + _detail_api_outage_note(missing)
        )
    elif missing:
        upgrade_status = "incomplete"
        upgrade_detail = (
            f"Upgrade-test results are missing for {len(missing)} of {len(checked)} stable releases. "
            + _detail_api_outage_note(missing)
        )
    else:
        upgrade_status = "ready"
        upgrade_detail = "Upgrade pass and fail counts were read for every stable release in this window."

    if not github:
        github_status = "unavailable"
        github_detail = "GitHub issues were not fetched."
    elif github.get("errors"):
        github_status = "incomplete"
        github_detail = "GitHub issues were only partly read."
    else:
        open_now = (github.get("insights") or {}).get("open_now")
        github_status = "ready"
        count = f"{open_now} open GitHub issues" if isinstance(open_now, int) else "The open GitHub issues"
        github_detail = (
            f"{count} were read from okd-project/okd. "
            "That number is the issue list. It is not a count of release problems."
        )

    if not telemetry or telemetry.get("status") == "unavailable":
        telemetry_status = "unavailable"
        telemetry_detail = (telemetry or {}).get("reason") or "Snowflake telemetry was not included in this build."
    else:
        telemetry_status = "ready"
        telemetry_detail = "Cluster telemetry was read for this window."

    return [
        {"id": "releases", "name": "Releases", "status": release_status, "detail": release_detail},
        {"id": "upgrade_tests", "name": "Upgrade tests", "status": upgrade_status, "detail": upgrade_detail},
        {"id": "github", "name": "GitHub", "status": github_status, "detail": github_detail},
        {"id": "telemetry", "name": "Telemetry", "status": telemetry_status, "detail": telemetry_detail},
    ]


def build_line_status(releases: list[dict], report_end: date, exceptions: list | None = None) -> list[dict]:
    """Per-line finished-gap stats, unfinished wait, and handoff label.

    The unfinished wait is not a finished wait and is not included in P50.
    """
    exceptions = exceptions or []
    lines = _line_members(releases)
    ordered = sorted(lines, key=version_key)
    rows = []
    for index, version in enumerate(ordered):
        dated = sorted(lines[version]["dated"], key=lambda r: r["created_date"])
        undated = lines[version]["undated"]
        in_window = [
            r for r in dated
            if not r.get("anchor_only") and not r.get("prior_context")
        ]
        # Completed release-to-release intervals only (open "days since" excluded).
        gaps = _finished_gaps(dated)
        block = _percentile_block(gaps)
        within_target = sum(1 for g in gaps if g <= 10)
        over_15 = sum(1 for g in gaps if g > 15)
        last = dated[-1] if dated else None
        last_date = last["created_date"] if last else None
        days_since = (report_end - last_date).days if last_date else None
        successor = ordered[index + 1] if index + 1 < len(ordered) else None
        status = "active"
        note = ""
        resumed = False
        if successor:
            succ_dated = sorted(lines[successor]["dated"], key=lambda r: r["created_date"])
            succ_first = succ_dated[0] if succ_dated else None
            if last is None or succ_first is None:
                status = "unknown"
                note = "A newer line exists and its date is unavailable."
            else:
                resumed = any(r["created_date"] > succ_first["created_date"] for r in dated)
                if succ_first["created_date"] > last["created_date"] and not resumed:
                    status = "replaced"
                    note = (
                        f"{successor} replaced {version}. "
                        f"The last {version} release is still {last['name']}. "
                        f"{succ_first['name']} is the first release of the new line."
                    )
        written = None if resumed else _written_line_reason(version, last_date, exceptions)
        if written:
            note = written.get("reason") or note
        rows.append({
            "version": version,
            "n": block["n"],
            "p50": block["p50"],
            "p75": block["p75"],
            "p90": block["p90"],
            "mean": block["mean"],
            "max": block["max"],
            "pct_le_10": round(within_target / len(gaps) * 100, 1) if gaps else None,
            "gaps_over_15": over_15,
            "gaps": gaps,
            "days_since_last": days_since,
            "last_release": last["name"] if last else (undated[0]["name"] if undated else None),
            "last_date": last_date.isoformat() if last_date else None,
            "status": status,
            "note": note,
            "in_window_count": len(in_window),
        })
    return rows


def _finish_lead(block: dict) -> dict:
    days = [
        row["days_to_stable"]
        for row in block.get("rows") or []
        if row.get("days_to_stable") is not None and row.get("first_confirmed")
    ]
    block["percentiles"] = _percentile_block(days) if days else None
    return block


def _compute_rebase_lead_times(releases, events, published=None, scan_complete=False):
    return rebase_lead_time(releases, published or {}, events, scan_complete=scan_complete)


def _compute_scos_lead_times(releases, events, scan_complete=False):
    return scos_lead_time(releases, events, scan_complete=scan_complete)


def _dated(releases):
    return [r for r in releases if r.get("created_date")]


def _compute_monthly(releases):
    releases = _dated(releases)
    if not releases:
        return {
            "months": [],
            "total": [],
            "accepted": [],
            "accepted_stable": [],
            "rejected": [],
            "cumulative": [],
        }

    dates = [r["created_date"] for r in releases]
    start_month = min(dates).replace(day=1)
    end_month = max(dates).replace(day=1)

    months_ordered = []
    current = start_month
    while current <= end_month:
        months_ordered.append(current)
        if current.month == 12:
            current = current.replace(year=current.year + 1, month=1)
        else:
            current = current.replace(month=current.month + 1)

    month_labels, totals, accepted, accepted_stable, rejected = [], [], [], [], []
    for m in months_ordered:
        label = MONTH_NAMES[m.month - 1]
        if len(months_ordered) > 12 or months_ordered[0].year != months_ordered[-1].year:
            label = f"{label} {m.year}"
        month_labels.append(label)
        month_releases = [
            r for r in releases
            if r["created_date"].year == m.year and r["created_date"].month == m.month
        ]
        totals.append(len(month_releases))
        # Legacy: all Accepted phases (any class).
        accepted.append(sum(1 for r in month_releases if r["phase"] == "Accepted"))
        # Chart / Summary alignment: accepted stable predicate only.
        accepted_stable.append(sum(1 for r in month_releases if is_accepted_stable(r)))
        rejected.append(sum(1 for r in month_releases if r["phase"] == "Rejected"))

    cumulative, running = [], 0
    for t in totals:
        running += t
        cumulative.append(running)

    return {
        "months": month_labels,
        "total": totals,
        "accepted": accepted,
        "accepted_stable": accepted_stable,
        "rejected": rejected,
        "cumulative": cumulative,
    }


def _parse_github(raw):
    if not raw or not isinstance(raw, dict):
        return None
    # Older snapshots stay renderable: backfill period + quarter metrics from
    # issue records when the fetch did not already embed them.
    result = dict(raw)
    insights = dict(result.get("insights") or {})
    report_end = None
    if result.get("report_end_utc"):
        report_end = date.fromisoformat(str(result["report_end_utc"])[:10])
    needed = {
        "avg_resolution_days",
        "median_resolution_days",
        "resolved_within_30d_share",
        "avg_resolve_days",
        "unlabeled_needs_info_share",
        "still_open_from_period",
        "net_backlog_change",
    }
    if (
        not needed.issubset(insights)
        and result.get("report_start_utc")
        and report_end is not None
    ):
        activity = summarize_issue_activity(
            result.get("issues") or [],
            date.fromisoformat(str(result["report_start_utc"])[:10]),
            report_end,
        )
        for key, value in activity.items():
            insights.setdefault(key, value)
    if "quarter" not in insights and report_end is not None:
        insights["quarter"] = build_quarter_insights(result.get("issues") or [], report_end)
    result["insights"] = insights
    return result


def group_small_operators(ranked: list[dict], threshold: int = 5) -> list[dict]:
    """Fold operators seen on fewer than `threshold` clusters into one Other row."""
    if not ranked:
        return []
    large = []
    small_count = 0
    small_share = 0.0
    for row in ranked:
        name = row.get("name") or ""
        count = int(row.get("cluster_count") or 0)
        if name == "Other":
            small_count += count
            small_share += float(row.get("share") or 0)
            continue
        if count < threshold:
            small_count += count
            small_share += float(row.get("share") or 0)
            continue
        large.append(dict(row))
    if small_count:
        large.append({
            "rank": len(large) + 1,
            "name": "Other",
            "cluster_count": small_count,
            "share": round(small_share, 1),
            "trend": None,
        })
    for i, row in enumerate(large, 1):
        row["rank"] = i
    return large


def _parse_telemetry(raw):
    if not raw or not isinstance(raw, dict):
        return None
    if raw.get("status") == "unavailable":
        return {
            "status": "unavailable",
            "reason": raw.get("reason") or "Snowflake telemetry query failed",
            "date_range": raw.get("date_range") or {},
        }

    dr = raw.get("date_range", {})
    snapshot_at = raw.get("snapshot_at")
    age_days = telemetry_age_days(snapshot_at)
    result = {
        "date_range": dr,
        "snapshot_at": snapshot_at,
        "snapshot_age_days": age_days,
        "snapshot_stale": telemetry_is_stale(snapshot_at),
        "activity_window_days": raw.get("activity_window_days", 28),
        "adoption": raw.get("adoption"),
        "operator_popularity": raw.get("operator_popularity"),
        "schema_version": raw.get("schema_version"),
        "trends": raw.get("trends"),
        # Future authenticated refreshes may attach aggregate diagnostics here
        # (new/returning/missing cluster counts, version changers, daily volume).
        # Never publish raw cluster IDs.
        "diagnostics": raw.get("diagnostics"),
    }

    dc = raw.get("deployment_count", [])
    if isinstance(dc, list) and dc:
        row = dc[0]
        result["unique_clusters"] = _int_val(row, ["UNIQUE_CLUSTERS", "unique_clusters"])
        result["total_cluster_days"] = _int_val(row, ["TOTAL_CLUSTER_DAYS", "total_cluster_days"])
        result["active_reporting_clusters"] = _int_val(
            row, ["ACTIVE_REPORTING_CLUSTERS", "active_reporting_clusters", "UNIQUE_CLUSTERS", "unique_clusters"]
        )
    else:
        result["unique_clusters"] = 0
        result["total_cluster_days"] = 0
        result["active_reporting_clusters"] = 0

    # Prefer snapshot fields when present
    if raw.get("snapshot"):
        snap = raw["snapshot"]
        result["active_reporting_clusters"] = snap.get("active_reporting_clusters", result["active_reporting_clusters"])
        result["sizes"] = [(r["name"], r["count"]) for r in snap.get("sizes", [])]
        result["versions"] = [(r["name"], r["count"]) for r in snap.get("versions", [])]
        result["platforms"] = [(r["name"], r["count"]) for r in snap.get("platforms", [])]
        result["snapshot_label"] = snap.get("label", "")
    else:
        ds = raw.get("deployment_size_stats", [])
        if isinstance(ds, list) and ds:
            row = ds[0]
            result["avg_nodes"] = _float_val(row, ["AVG_NODES", "avg_nodes"])
            result["median_nodes"] = _float_val(row, ["MEDIAN_NODES", "median_nodes"])
            result["min_nodes"] = _int_val(row, ["MIN_NODES", "min_nodes"])
            result["max_nodes"] = _int_val(row, ["MAX_NODES", "max_nodes"])
        else:
            result["avg_nodes"] = result["median_nodes"] = 0
            result["min_nodes"] = result["max_nodes"] = 0
        sizes = raw.get("deployment_sizes", [])
        result["sizes"] = _extract_pairs(sizes, ["CLUSTER_SIZE", "cluster_size"], ["CLUSTER_COUNT", "cluster_count"])
        versions = raw.get("versions", [])
        result["versions"] = _extract_pairs(versions, ["MAJOR_MINOR", "major_minor"], ["CLUSTER_COUNT", "cluster_count"])
        platforms = raw.get("platforms", [])
        result["platforms"] = _extract_pairs(platforms, ["PLATFORM", "platform"], ["CLUSTER_COUNT", "cluster_count"])

    if "avg_nodes" not in result:
        result["avg_nodes"] = result["median_nodes"] = 0
        result["min_nodes"] = result["max_nodes"] = 0

    operators = raw.get("top_operators", [])
    result["top_operators"] = _extract_pairs(
        operators, ["OPERATOR_NAME", "operator_name"], ["CLUSTER_COUNT", "cluster_count"]
    )
    if result.get("operator_popularity"):
        ranked = group_small_operators(result["operator_popularity"].get("ranked") or [])
        result["operator_popularity"]["ranked"] = ranked
        result["top_operators"] = [(o["name"], o["cluster_count"]) for o in ranked]
    return result


def _int_val(row, keys):
    for k in keys:
        if k in row:
            try:
                return int(row[k])
            except (ValueError, TypeError):
                pass
    return 0


def _float_val(row, keys):
    for k in keys:
        if k in row:
            try:
                return float(row[k])
            except (ValueError, TypeError):
                pass
    return 0.0


def _extract_pairs(data, name_keys, count_keys):
    if not isinstance(data, list):
        return []
    result = []
    for row in data:
        name = None
        for k in name_keys:
            if k in row:
                name = row[k]
                break
        count = 0
        for k in count_keys:
            if k in row:
                try:
                    count = int(row[k])
                except (ValueError, TypeError):
                    pass
                break
        if name is not None:
            result.append((str(name), count))
    return result
