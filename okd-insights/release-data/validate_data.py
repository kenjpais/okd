"""Validate raw and derived report data; never invent confident KPIs from bad inputs."""

from __future__ import annotations

from datetime import date
from typing import Any


def _issue(status: str, code: str, message: str, metric_id: str | None = None) -> dict:
    return {
        "status": status,  # pass | warning | unavailable
        "code": code,
        "message": message,
        "metric_id": metric_id,
    }


def validate_distribution(counts: list[int], denominator: int, label: str) -> dict:
    total = sum(counts)
    if denominator <= 0:
        return _issue("unavailable", "empty_denominator", f"{label}: denominator is zero")
    if total != denominator:
        return _issue(
            "warning",
            "distribution_mismatch",
            f"{label}: group total {total} != denominator {denominator}",
            "version_snapshot",
        )
    return _issue("pass", "ok", f"{label}: totals reconcile")


def validate_pass_vs_runs(successes: int, paths: int, label: str) -> dict:
    if successes > paths and paths > 0:
        return _issue(
            "warning",
            "successes_exceed_paths",
            f"{label}: successes ({successes}) exceed paths ({paths}); do not render as pass/total",
            "upgrade_test_runs",
        )
    return _issue("pass", "ok", f"{label}: upgrade counts consistent")


def validate_acceptance_labelling(has_all_candidates: bool) -> dict:
    """Accepted/(Accepted+Rejected) on fetched tags. Missing candidates are not a warning."""
    del has_all_candidates
    return _issue(
        "pass",
        "accepted_tag_scope",
        "Acceptance rate is accepted divided by accepted plus rejected on fetched tags.",
        "acceptance_rate",
    )


def validate_provenance(doc: dict) -> dict:
    required = ["schema_version", "generated_at_utc"]
    missing = [k for k in required if k not in doc]
    if missing:
        return _issue(
            "warning",
            "missing_provenance",
            f"Missing provenance fields: {', '.join(missing)}",
        )
    return _issue("pass", "ok", "Provenance present")


def build_data_quality(
    issues: list[dict],
    *,
    observation_count: int = 0,
    unknown_count: int = 0,
) -> dict:
    statuses = {i["status"] for i in issues}
    if "unavailable" in statuses:
        overall = "unavailable"
    elif "warning" in statuses:
        overall = "warning"
    else:
        overall = "pass"
    return {
        "status": overall,
        "observation_count": observation_count,
        "unknown_count": unknown_count,
        "issues": issues,
        "explanation": _overall_explanation(overall, issues),
    }


def _overall_explanation(overall: str, issues: list[dict]) -> str:
    if overall == "pass":
        return "All validation checks passed."
    warnings = [i["message"] for i in issues if i["status"] != "pass"]
    return "; ".join(warnings[:5]) if warnings else overall


def validate_report_inputs(
    streams_doc: dict | None,
    releases: list[dict],
    start: date,
    end: date,
) -> dict:
    del start, end  # Window bounds are reserved for future date checks.
    issues: list[Any] = []
    if streams_doc:
        issues.append(validate_provenance(streams_doc))

    for r in releases:
        up = r.get("upgrades") or {}
        successes = up.get("successful_runs", up.get("total_successes", 0))
        paths = up.get("unique_paths_observed", up.get("total_paths", 0))
        if successes or paths:
            issues.append(validate_pass_vs_runs(successes, paths, r.get("name", "?")))

    failed_detail = [r for r in releases if r.get("detail_ok") is False]
    if failed_detail:
        issues.append(_issue(
            "warning",
            "detail_unavailable",
            (
                f"{len(failed_detail)} release detail API calls failed. "
                "Job and upgrade counts are left unavailable. "
                "Accepted or rejected still comes from the tag list."
            ),
            "job_results",
        ))

    return build_data_quality(issues, observation_count=len(releases))
