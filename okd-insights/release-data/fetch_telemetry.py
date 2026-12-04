#!/usr/bin/env python3
"""Fetch OKD telemetry from Snowflake for the insights report."""

from __future__ import annotations

import argparse
import calendar
import json
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from typing import Any, Optional

CONNECTION = "red_hat_telemetry"
DATABASE = "TELEMETRY_DB"
SCHEMA = "MARTS"

# Major version threshold: below → older, at/above → newer (OKD 5.x era).
NEWER_MAJOR_MIN = 5
# Operator spike: share gain across the year, or large absolute growth.
OPERATOR_SPIKE_SHARE_GAIN = 10.0
OPERATOR_SPIKE_MIN_ABS_GAIN = 5
OPERATOR_SPIKE_GROWTH_FACTOR = 2.0

# Canonical snapshot: one latest row per CLUSTER_ID in activity window ending on snapshot_date
QUERY_SNAPSHOT_COUNT = """
WITH latest AS (
  SELECT CLUSTER_ID, MAX(DATE) AS LAST_DATE
  FROM {db}.{schema}.TELEMETRY
  WHERE OKD_VERSION IS NOT NULL
    AND DATE >= DATEADD(day, -{window}, '{snapshot}')
    AND DATE <= '{snapshot}'
  GROUP BY CLUSTER_ID
)
SELECT COUNT(*) AS active_reporting_clusters
FROM latest
""".strip()

QUERY_SNAPSHOT_VERSIONS = """
WITH latest AS (
  SELECT CLUSTER_ID, MAX(DATE) AS LAST_DATE
  FROM {db}.{schema}.TELEMETRY
  WHERE OKD_VERSION IS NOT NULL
    AND DATE >= DATEADD(day, -{window}, '{snapshot}')
    AND DATE <= '{snapshot}'
  GROUP BY CLUSTER_ID
),
snap AS (
  SELECT t.CLUSTER_ID,
         SPLIT_PART(t.OKD_VERSION, '.', 1) || '.' || SPLIT_PART(t.OKD_VERSION, '.', 2) AS major_minor
  FROM {db}.{schema}.TELEMETRY t
  INNER JOIN latest l ON t.CLUSTER_ID = l.CLUSTER_ID AND t.DATE = l.LAST_DATE
  WHERE t.OKD_VERSION IS NOT NULL
)
SELECT major_minor, COUNT(DISTINCT CLUSTER_ID) AS cluster_count
FROM snap
GROUP BY major_minor
ORDER BY cluster_count DESC
""".strip()

QUERY_TOP_OPERATORS = """
WITH latest AS (
  SELECT CLUSTER_ID, MAX(DATE) AS LAST_DATE
  FROM {db}.{schema}.TELEMETRY
  WHERE OKD_VERSION IS NOT NULL
    AND DATE >= DATEADD(day, -{window}, '{snapshot}')
    AND DATE <= '{snapshot}'
  GROUP BY CLUSTER_ID
),
active AS (
  SELECT CLUSTER_ID FROM latest
)
SELECT
  op.NAME AS operator_name,
  COUNT(DISTINCT op.CLUSTER_ID) AS cluster_count
FROM {db}.{schema}.TELEMETRY_OPERATOR_SUCCEEDED op
INNER JOIN active a ON op.CLUSTER_ID = a.CLUSTER_ID
WHERE op.DATE >= DATEADD(day, -{window}, '{snapshot}')
  AND op.DATE <= '{snapshot}'
GROUP BY op.NAME
ORDER BY cluster_count DESC
LIMIT 50
""".strip()

# Rolling 12-point trends: one activity-window snapshot per reporting date.
QUERY_TREND_VERSIONS = """
WITH points AS (
  SELECT column1::DATE AS point_date FROM VALUES
    {point_values}
),
latest AS (
  SELECT p.point_date, t.CLUSTER_ID, MAX(t.DATE) AS LAST_DATE
  FROM points p
  INNER JOIN {db}.{schema}.TELEMETRY t
    ON t.OKD_VERSION IS NOT NULL
   AND t.DATE >= DATEADD(day, -{window}, p.point_date)
   AND t.DATE <= p.point_date
  GROUP BY p.point_date, t.CLUSTER_ID
),
snap AS (
  SELECT l.point_date,
         t.CLUSTER_ID,
         SPLIT_PART(t.OKD_VERSION, '.', 1) || '.' || SPLIT_PART(t.OKD_VERSION, '.', 2) AS major_minor
  FROM {db}.{schema}.TELEMETRY t
  INNER JOIN latest l ON t.CLUSTER_ID = l.CLUSTER_ID AND t.DATE = l.LAST_DATE
  WHERE t.OKD_VERSION IS NOT NULL
)
SELECT point_date AS report_date,
       major_minor,
       COUNT(DISTINCT CLUSTER_ID) AS cluster_count
FROM snap
GROUP BY point_date, major_minor
ORDER BY point_date, cluster_count DESC
""".strip()

QUERY_TREND_OPERATORS = """
WITH points AS (
  SELECT column1::DATE AS point_date FROM VALUES
    {point_values}
),
latest AS (
  SELECT p.point_date, t.CLUSTER_ID, MAX(t.DATE) AS LAST_DATE
  FROM points p
  INNER JOIN {db}.{schema}.TELEMETRY t
    ON t.OKD_VERSION IS NOT NULL
   AND t.DATE >= DATEADD(day, -{window}, p.point_date)
   AND t.DATE <= p.point_date
  GROUP BY p.point_date, t.CLUSTER_ID
),
active AS (
  SELECT point_date, CLUSTER_ID FROM latest
)
SELECT a.point_date AS report_date,
       op.NAME AS operator_name,
       COUNT(DISTINCT op.CLUSTER_ID) AS cluster_count
FROM {db}.{schema}.TELEMETRY_OPERATOR_SUCCEEDED op
INNER JOIN active a ON op.CLUSTER_ID = a.CLUSTER_ID
WHERE op.DATE >= DATEADD(day, -{window}, a.point_date)
  AND op.DATE <= a.point_date
GROUP BY a.point_date, op.NAME
ORDER BY a.point_date, cluster_count DESC
""".strip()


class QueryFailed(RuntimeError):
    pass


def trend_point_dates(snapshot: date) -> list[date]:
    """Exactly 12 UTC reporting points: 11 prior month-ends, then snapshot."""
    points: list[date] = []
    for k in range(11, 0, -1):
        month_index = snapshot.month - 1 - k
        year = snapshot.year + month_index // 12
        month = month_index % 12 + 1
        points.append(date(year, month, calendar.monthrange(year, month)[1]))
    points.append(snapshot)
    return points


def _sql_date_values(points: list[date]) -> str:
    return ",\n    ".join(f"('{p.isoformat()}')" for p in points)


def parse_major(version: Optional[str]) -> Optional[int]:
    if not version:
        return None
    try:
        return int(str(version).split(".")[0])
    except (ValueError, TypeError, IndexError):
        return None


def classify_version_counts(
    versions: list[dict],
    *,
    newer_major_min: int = NEWER_MAJOR_MIN,
) -> dict:
    """Split version buckets into older / newer / unclassified counts and shares."""
    older = newer = unclassified = 0
    normalized = []
    for row in versions:
        version = str(row.get("version") or row.get("name") or "")
        try:
            count = int(row.get("cluster_count") if "cluster_count" in row else row.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        normalized.append({"version": version, "cluster_count": count})
        major = parse_major(version)
        if major is None:
            unclassified += count
        elif major >= newer_major_min:
            newer += count
        else:
            older += count
    active = older + newer + unclassified
    older_share = round(older / active * 100, 1) if active else None
    newer_share = round(newer / active * 100, 1) if active else None
    return {
        "versions": normalized,
        "active_reporting_clusters": active,
        "older_clusters": older,
        "newer_clusters": newer,
        "unclassified_clusters": unclassified,
        "older_share": older_share,
        "newer_share": newer_share,
    }


def build_trend_points(
    point_dates: list[date],
    versions_by_date: dict[str, list[dict]],
    *,
    newer_major_min: int = NEWER_MAJOR_MIN,
) -> list[dict]:
    """Assemble the 12-point trends series from per-date version buckets."""
    points = []
    prev_active = None
    for point in point_dates:
        key = point.isoformat()
        classified = classify_version_counts(
            versions_by_date.get(key) or [],
            newer_major_min=newer_major_min,
        )
        active = classified["active_reporting_clusters"]
        change = None if prev_active is None else active - prev_active
        points.append({
            "date": key,
            **classified,
            "cluster_change_from_previous": change,
        })
        prev_active = active
    return points


def detect_operator_spikes(
    operators_by_date: dict[str, list[dict]],
    active_by_date: dict[str, int],
    point_dates: list[date],
) -> list[dict]:
    """Find operators with a meaningful usage spike across the 12 points."""
    all_names: set[str] = set()
    counts_by_date: dict[str, dict[str, int]] = {}
    for point in point_dates:
        key = point.isoformat()
        counts = {
            row["name"]: int(row.get("count") or row.get("cluster_count") or 0)
            for row in (operators_by_date.get(key) or [])
        }
        counts_by_date[key] = counts
        all_names.update(counts)

    spikes = []
    for name in sorted(all_names):
        rows = []
        for point in point_dates:
            key = point.isoformat()
            active = active_by_date.get(key) or 0
            count = counts_by_date.get(key, {}).get(name, 0)
            share = round(count / active * 100, 1) if active else 0.0
            rows.append({"date": key, "cluster_count": count, "share": share})
        if len(rows) < 2:
            continue
        first, last = rows[0], rows[-1]
        shares = [r["share"] for r in rows]
        share_gain = round(max(shares) - min(shares), 1)
        abs_gain = last["cluster_count"] - first["cluster_count"]
        grew_fast = (
            first["cluster_count"] > 0
            and last["cluster_count"] >= first["cluster_count"] * OPERATOR_SPIKE_GROWTH_FACTOR
            and abs_gain >= OPERATOR_SPIKE_MIN_ABS_GAIN
        )
        share_spike = share_gain >= OPERATOR_SPIKE_SHARE_GAIN and abs_gain >= OPERATOR_SPIKE_MIN_ABS_GAIN
        if not (grew_fast or share_spike):
            continue
        spikes.append({
            "name": name,
            "first_count": first["cluster_count"],
            "last_count": last["cluster_count"],
            "first_share": first["share"],
            "last_share": last["share"],
            "share_gain": share_gain,
        })
    spikes.sort(key=lambda r: (-r["share_gain"], -r["last_count"], r["name"]))
    return spikes


def summarize_management_answers(points: list[dict], spikes: list[dict]) -> dict:
    """Derive plain answers to the four leadership questions from trend points."""
    if not points:
        return {
            "adoption_5x": None,
            "older_vs_newer": None,
            "population": None,
            "operator_spikes": None,
        }

    first_newer_idx = next((i for i, p in enumerate(points) if (p.get("newer_clusters") or 0) > 0), None)
    if first_newer_idx is None:
        adoption = {
            "status": "no_5x_observed",
            "before_active_reporting_clusters": points[0]["active_reporting_clusters"],
            "before_date": points[0]["date"],
            "end_active_reporting_clusters": points[-1]["active_reporting_clusters"],
            "end_on_5x": 0,
            "end_on_5x_share": points[-1].get("newer_share"),
            "end_date": points[-1]["date"],
            "summary": (
                f"Before any 5.x observation in this window, {points[0]['active_reporting_clusters']} "
                f"clusters reported ({points[0]['date']}). No 5.x adopters appear by {points[-1]['date']}."
            ),
        }
    else:
        before = points[first_newer_idx - 1] if first_newer_idx > 0 else points[0]
        end = points[-1]
        adoption = {
            "status": "observed",
            "before_active_reporting_clusters": before["active_reporting_clusters"],
            "before_date": before["date"],
            "first_5x_date": points[first_newer_idx]["date"],
            "end_active_reporting_clusters": end["active_reporting_clusters"],
            "end_on_5x": end["newer_clusters"],
            "end_on_5x_share": end.get("newer_share"),
            "end_date": end["date"],
            "summary": (
                f"Just before 5.x appeared ({before['date']}), {before['active_reporting_clusters']} "
                f"clusters reported. By {end['date']}, {end['newer_clusters']} of "
                f"{end['active_reporting_clusters']} were on 5.x"
                + (f" ({end['newer_share']}%)." if end.get("newer_share") is not None else ".")
            ),
        }

    start_older, end_older = points[0].get("older_share"), points[-1].get("older_share")
    start_newer, end_newer = points[0].get("newer_share"), points[-1].get("newer_share")
    older_declining = (
        start_older is not None and end_older is not None and end_older < start_older
    )
    newer_rising = (
        start_newer is not None and end_newer is not None and end_newer > start_newer
    )
    if older_declining and newer_rising:
        mix_status = "shifting_to_newer"
    elif older_declining or newer_rising:
        mix_status = "partial_shift"
    else:
        mix_status = "not_shifting_to_newer"
    older_vs_newer = {
        "status": mix_status,
        "start_older_share": start_older,
        "end_older_share": end_older,
        "start_newer_share": start_newer,
        "end_newer_share": end_newer,
        "summary": (
            f"Older share {start_older}% → {end_older}%; newer share {start_newer}% → {end_newer}%."
            if None not in (start_older, end_older, start_newer, end_newer)
            else "Older/newer shares unavailable."
        ),
    }

    start_pop = points[0]["active_reporting_clusters"]
    end_pop = points[-1]["active_reporting_clusters"]
    if end_pop > start_pop:
        pop_status = "increasing"
    elif end_pop < start_pop:
        pop_status = "decreasing"
    else:
        pop_status = "flat"
    population = {
        "status": pop_status,
        "start": start_pop,
        "end": end_pop,
        "start_date": points[0]["date"],
        "end_date": points[-1]["date"],
        "summary": (
            f"Active reporting clusters {start_pop} ({points[0]['date']}) → "
            f"{end_pop} ({points[-1]['date']})."
        ),
    }

    if spikes:
        top = spikes[0]
        spike_summary = (
            f"{len(spikes)} operator(s) spiked. Largest: {top['name']} "
            f"({top['first_share']}% → {top['last_share']}%)."
        )
    else:
        spike_summary = "No operator met the spike threshold over the last 12 points."
    operator_spikes = {
        "status": "spikes_detected" if spikes else "no_spikes",
        "count": len(spikes),
        "operators": [s["name"] for s in spikes[:10]],
        "summary": spike_summary,
    }

    return {
        "adoption_5x": adoption,
        "older_vs_newer": older_vs_newer,
        "population": population,
        "operator_spikes": operator_spikes,
    }


def _rows_by_date(rows: Any, date_keys: tuple[str, ...], name_key: str, count_key: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    if not isinstance(rows, list):
        return out
    for row in rows:
        report_date = None
        for key in date_keys:
            if key in row and row[key] is not None:
                report_date = str(row[key])[:10]
                break
            for rk, rv in row.items():
                if rk.lower() == key.lower() and rv is not None:
                    report_date = str(rv)[:10]
                    break
            if report_date:
                break
        if not report_date:
            continue
        name = None
        for k, v in row.items():
            if k.lower() == name_key.lower():
                name = v
                break
        count = 0
        for k, v in row.items():
            if k.lower() == count_key.lower():
                try:
                    count = int(v)
                except (TypeError, ValueError):
                    count = 0
                break
        if name is None:
            continue
        out[report_date].append({"name": str(name), "count": count, "version": str(name), "cluster_count": count})
    return out


def run_query(sql):
    cmd = ["snow", "sql", "-q", sql, "--connection", CONNECTION, "--format", "json"]
    print("Running: snow sql ...", file=sys.stderr)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise QueryFailed(str(exc)) from exc
    except FileNotFoundError as exc:
        raise QueryFailed(
            "Snowflake CLI 'snow' is not installed and no Snowflake connection is configured"
        ) from exc
    stdout = "\n".join(
        line for line in result.stdout.splitlines()
        if not any(skip in line for skip in ["Initiating", "Going to open", "browser window", "Sandbox"])
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "snow sql failed").strip()
        raise QueryFailed(detail.splitlines()[-1][:300])
    if not stdout.strip():
        return []
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise QueryFailed("Snowflake output was not JSON") from exc


def _int_row(rows, *keys):
    if not isinstance(rows, list) or not rows:
        return 0
    row = rows[0]
    for k in keys:
        if k in row:
            try:
                return int(row[k])
            except (ValueError, TypeError):
                pass
        # case variants
        for rk, rv in row.items():
            if rk.lower() == k.lower():
                try:
                    return int(rv)
                except (ValueError, TypeError):
                    pass
    return 0


def _pairs(rows, name_key, count_key):
    out = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        name = row.get(name_key) or row.get(name_key.upper()) or row.get(name_key.lower())
        if name is None:
            for k, v in row.items():
                if k.lower() == name_key.lower():
                    name = v
                    break
        count = 0
        for k, v in row.items():
            if k.lower() == count_key.lower():
                try:
                    count = int(v)
                except (ValueError, TypeError):
                    count = 0
                break
        if name is not None:
            out.append({"name": str(name), "count": count})
    return out


def _emit_unavailable(start, end, exc):
    print(f"Snowflake unavailable: {exc}", file=sys.stderr)
    print(json.dumps({
        "schema_version": 3,
        "status": "unavailable",
        "reason": f"Snowflake telemetry query failed: {exc}",
        "date_range": {"start": start.isoformat(), "end": end.isoformat()},
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }, indent=2))


def build_operator_popularity(op_rows, active_count):
    ranked = []
    small_count = 0
    small_share = 0.0
    for row in _pairs(op_rows, "operator_name", "cluster_count"):
        share = round(row["count"] / active_count * 100, 1) if active_count else 0.0
        if row["count"] < 5:
            small_count += row["count"]
            small_share += share
            continue
        ranked.append({
            "rank": len(ranked) + 1,
            "name": row["name"],
            "cluster_count": row["count"],
            "share": share,
            "trend": None,
        })
    if small_count:
        ranked.append({
            "rank": len(ranked) + 1,
            "name": "Other",
            "cluster_count": small_count,
            "share": round(small_share, 1),
            "trend": None,
        })
    # Highlight high-share operators as community packaging candidates
    candidates = [r["name"] for r in ranked if r["name"] != "Other" and r["share"] >= 5.0][:10]
    callout = (
        "Candidates for community packaging focus (share ≥ 5% of active reporting clusters): "
        + (", ".join(candidates) if candidates else "none above threshold yet")
    )
    return {
        "metric_id": "operator_popularity",
        "denominator": active_count,
        "ranked": ranked,
        "callout": callout,
    }


def main():
    parser = argparse.ArgumentParser(description="Fetch OKD telemetry (local report only)")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--snapshot-date", help="As-of date for canonical snapshot (default: end-date)")
    parser.add_argument("--activity-window-days", type=int, default=28)
    args = parser.parse_args()

    today = datetime.now(timezone.utc).date()
    start = date.fromisoformat(args.start_date) if args.start_date else date(today.year, ((today.month - 1) // 3) * 3 + 1, 1)
    end = date.fromisoformat(args.end_date) if args.end_date else today
    snapshot = date.fromisoformat(args.snapshot_date) if args.snapshot_date else end
    window = args.activity_window_days

    print(f"Date range: {start} to {end}; snapshot={snapshot}; window={window}d", file=sys.stderr)

    fmt = dict(db=DATABASE, schema=SCHEMA, start=start.isoformat(), end=end.isoformat(),
               snapshot=snapshot.isoformat(), window=window)

    point_dates = trend_point_dates(snapshot)
    point_values = _sql_date_values(point_dates)
    results = {
        "schema_version": 3,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "date_range": {"start": start.isoformat(), "end": end.isoformat()},
        "snapshot_at": snapshot.isoformat(),
        "activity_window_days": window,
    }

    try:
        snap_count = run_query(QUERY_SNAPSHOT_COUNT.format(**fmt))
        active = _int_row(snap_count, "active_reporting_clusters", "ACTIVE_REPORTING_CLUSTERS")
        versions = run_query(QUERY_SNAPSHOT_VERSIONS.format(**fmt))
        op_rows = run_query(QUERY_TOP_OPERATORS.format(**fmt))
        trend_version_rows = run_query(QUERY_TREND_VERSIONS.format(
            db=DATABASE, schema=SCHEMA, window=window, point_values=point_values,
        ))
        trend_operator_rows = run_query(QUERY_TREND_OPERATORS.format(
            db=DATABASE, schema=SCHEMA, window=window, point_values=point_values,
        ))
    except QueryFailed as exc:
        _emit_unavailable(start, end, exc)
        return

    results["snapshot"] = {
        "active_reporting_clusters": active,
        "label": (
            f"Latest observation per active reporting cluster, as of {snapshot.isoformat()} UTC; "
            f"active window: {window} days."
        ),
        "versions": _pairs(versions, "major_minor", "cluster_count"),
    }
    results["versions"] = versions
    results["top_operators"] = op_rows
    results["operator_popularity"] = build_operator_popularity(op_rows, active)

    versions_by_date = _rows_by_date(
        trend_version_rows, ("report_date", "point_date", "REPORT_DATE"), "major_minor", "cluster_count",
    )
    # Normalize version rows for classify_version_counts
    versions_by_date = {
        d: [{"version": r["name"], "cluster_count": r["count"]} for r in rows]
        for d, rows in versions_by_date.items()
    }
    trend_points = build_trend_points(point_dates, versions_by_date)
    active_by_date = {p["date"]: p["active_reporting_clusters"] for p in trend_points}
    operators_by_date = _rows_by_date(
        trend_operator_rows, ("report_date", "point_date", "REPORT_DATE"), "operator_name", "cluster_count",
    )
    spikes = detect_operator_spikes(operators_by_date, active_by_date, point_dates)
    answers = summarize_management_answers(trend_points, spikes)

    # Annotate snapshot operator popularity with spike names when present.
    spike_names = {s["name"] for s in spikes}
    for row in results["operator_popularity"]["ranked"]:
        if row["name"] in spike_names:
            row["trend"] = "spike"

    results["trends"] = {
        "activity_window_days": window,
        "newer_major_min": NEWER_MAJOR_MIN,
        "definition": (
            f"Last 12 monthly snapshots (through {snapshot.isoformat()}): "
            f"11 prior month-ends, then the snapshot date. "
            f"Active = reported a valid OKD version in the prior {window} days. "
            f"Majors >= {NEWER_MAJOR_MIN} count as newer; lower majors as older."
        ),
        "points": trend_points,
        "operator_spikes": spikes,
        "answers": answers,
    }

    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
