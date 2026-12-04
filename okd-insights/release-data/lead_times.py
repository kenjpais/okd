"""Lead time from dates that are already public.

A CentOS Stream CoreOS build writes its date into the build name.
Kubernetes writes its publish time on the GitHub release page.
The wait ends at the first accepted stable OKD release that contains that version.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

SCOS_STAMP = re.compile(r"(20\d{2})(\d{2})(\d{2})")

BOOT_FILES = (
    ("scos", "CentOS Stream CoreOS", "data/data/coreos/scos.json"),
    ("rhel10", "RHEL 10", "data/data/coreos/coreos-rhel-10.json"),
    ("rhel9", "RHEL 9", "data/data/coreos/coreos-rhel-9.json"),
)


def scos_built_on(build: str) -> Optional[date]:
    """Read the build date from a name such as 10.0.20260428-0."""
    if not build or build in ("unknown", "N/A"):
        return None
    for match in SCOS_STAMP.finditer(build):
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            continue
    return None


def k8s_key(version: str) -> str:
    text = (version or "").strip()
    if text.lower().startswith("v"):
        text = text[1:]
    return text


def parse_utc_date(value: str) -> Optional[date]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except (ValueError, TypeError):
        return None


def _accepted(releases) -> list:
    rows = []
    for release in releases or []:
        if release.get("phase") != "Accepted" or not release.get("created_date"):
            continue
        if release.get("read_ok") is False:
            continue
        if not release.get("name"):
            continue
        rows.append(release)
    rows.sort(key=lambda release: (release["created_date"], release["name"]))
    return rows


def _first_confirmed(candidate, releases, scan_complete: bool) -> bool:
    """A full scan confirms the oldest match. A partial set confirms a change from an older read release."""
    if scan_complete:
        return True
    older = [
        release for release in releases or []
        if release.get("phase") == "Accepted"
        and release.get("created_date")
        and release.get("stream") == candidate.get("stream")
        and (release["created_date"], release.get("name") or "") < (candidate["created_date"], candidate.get("name") or "")
    ]
    if any(release.get("read_ok") is False for release in older):
        return False
    return len(older) > 0


def _k8s_override(events, version: str):
    wanted = k8s_key(version)
    for event in events or []:
        if k8s_key(event.get("kubernetes_version") or "") == wanted and event.get("rebase_ready_at_utc"):
            return event
    return None


def _scos_override(events, build: str):
    built = scos_built_on(build)
    for event in events or []:
        other = event.get("scos_build") or ""
        if not event.get("scos_ready_at_utc"):
            continue
        if other == build or (built and scos_built_on(other) == built):
            return event
    return None


def _row_note(confirmed: bool, ready: Optional[date], missing: str) -> str:
    notes = []
    if not ready:
        notes.append(missing)
    if not confirmed:
        notes.append("Earlier stable tags were not read, so this may not be the first release.")
    return " ".join(notes)


def rebase_lead_time(releases, published: dict | None, events, scan_complete: bool = False) -> dict:
    accepted = _accepted(releases)
    first_by_version = {}
    for release in accepted:
        key = k8s_key(release.get("k8s_version") or "")
        if not key or key == "unknown":
            continue
        first_by_version.setdefault(key, release)
    if not first_by_version:
        return {
            "metric_id": "rebase_to_stable_hours",
            "status": "unavailable",
            "reason": "No accepted stable release included a Kubernetes version.",
            "rows": [],
        }
    published = published or {}
    rows = []
    for key, first in first_by_version.items():
        override = _k8s_override(events, key)
        if override:
            ready_raw = override.get("rebase_ready_at_utc")
            source = "Reviewed note"
            source_url = override.get("source_url") or ""
        else:
            ready_raw = published.get(key) or published.get(f"v{key}") or ""
            source = "GitHub release"
            source_url = f"https://github.com/kubernetes/kubernetes/releases/tag/v{key}"
        ready = parse_utc_date(ready_raw)
        confirmed = _first_confirmed(first, releases, scan_complete)
        days = (first["created_date"] - ready).days if ready and confirmed else None
        rows.append({
            "kubernetes_version": first.get("k8s_version") or f"v{key}",
            "rebase_ready_at_utc": ready.isoformat() if ready else "",
            "first_stable": first["name"],
            "first_stable_date": first["created_date"].isoformat(),
            "days_to_stable": days,
            "source": source,
            "source_url": source_url,
            "first_confirmed": confirmed,
            "note": _row_note(confirmed, ready, "GitHub publish time was not available."),
        })
    rows.sort(key=lambda row: row["first_stable_date"], reverse=True)
    measured = [row["days_to_stable"] for row in rows if row["days_to_stable"] is not None]
    return {
        "metric_id": "rebase_to_stable_hours",
        "status": "ok" if measured else "unavailable",
        "reason": None if measured else "GitHub publish times were not available for these Kubernetes versions.",
        "rows": rows,
    }


def scos_lead_time(releases, events, scan_complete: bool = False) -> dict:
    accepted = _accepted(releases)
    first_by_build = {}
    for release in accepted:
        build = release.get("coreos_build") or ""
        if not build or build in ("unknown", "N/A"):
            continue
        first_by_build.setdefault(build, release)
    if not first_by_build:
        return {
            "metric_id": "scos_to_stable_hours",
            "status": "unavailable",
            "reason": "No accepted stable release included a CentOS Stream CoreOS build.",
            "rows": [],
        }
    rows = []
    for build, first in first_by_build.items():
        override = _scos_override(events, build)
        if override:
            ready = parse_utc_date(override.get("scos_ready_at_utc"))
            source = "Reviewed note"
            source_url = override.get("source_url") or ""
        else:
            ready = scos_built_on(build)
            source = "Date in the build name"
            source_url = ""
        confirmed = _first_confirmed(first, releases, scan_complete)
        days = (first["created_date"] - ready).days if ready and confirmed else None
        rows.append({
            "scos_build": build,
            "scos_ready_at_utc": ready.isoformat() if ready else "",
            "first_stable": first["name"],
            "first_stable_date": first["created_date"].isoformat(),
            "days_to_stable": days,
            "source": source,
            "source_url": source_url,
            "first_confirmed": confirmed,
            "note": _row_note(confirmed, ready, "The build name has no date."),
        })
    rows.sort(key=lambda row: row["first_stable_date"], reverse=True)
    measured = [row["days_to_stable"] for row in rows if row["days_to_stable"] is not None]
    return {
        "metric_id": "scos_to_stable_hours",
        "status": "ok" if measured else "unavailable",
        "reason": None if measured else "No CentOS Stream CoreOS build name included a date.",
        "rows": rows,
    }


def boot_image_report(files: list[dict], report_start: date, report_end: date) -> dict:
    """Summarize commit dates for the installer boot-image files."""
    rows = []
    for item in files:
        dates = sorted(day for day in (parse_utc_date(value) for value in item.get("commits") or []) if day)
        last = dates[-1] if dates else None
        previous = dates[-2] if len(dates) > 1 else None
        rows.append({
            "id": item.get("id"),
            "label": item.get("label"),
            "path": item.get("path"),
            "build": item.get("build") or "",
            "last_update": last.isoformat() if last else "",
            "previous_update": previous.isoformat() if previous else "",
            "gap_days": (last - previous).days if last and previous else None,
            "days_since": (report_end - last).days if last else None,
            "updates_in_window": sum(1 for day in dates if report_start <= day <= report_end),
            "updates_seen": len(dates),
        })
    by_id = {row["id"]: row for row in rows}
    scos = by_id.get("scos") or {}
    rhel = by_id.get("rhel10") or {}
    reading = ""
    if scos.get("last_update") and rhel.get("last_update"):
        reading = (
            f"The SCOS boot image was last updated on {scos['last_update']}. "
            f"The RHEL 10 boot image was last updated on {rhel['last_update']}."
        )
        if scos.get("gap_days") is not None and rhel.get("gap_days") is not None:
            reading += (
                f" The wait before that SCOS update was {scos['gap_days']} days."
                f" The wait before that RHEL 10 update was {rhel['gap_days']} days."
            )
    if not rows or not any(row.get("last_update") for row in rows):
        return {
            "metric_id": "boot_image_update",
            "status": "unavailable",
            "reason": "Installer boot image history could not be read.",
            "rows": rows,
            "reading": "",
        }
    return {
        "metric_id": "boot_image_update",
        "status": "ok",
        "reason": None,
        "rows": rows,
        "reading": reading,
        "repo": "openshift/installer",
    }
