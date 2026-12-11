#!/usr/bin/env python3
"""Orchestrate the OKD insights report. One report includes releases, GitHub, and telemetry."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)

PRESETS = {
    "ytd": "Year to date (Jan 1 – today)",
    "prev-quarter": "Previous quarter",
    "current-quarter": "Current quarter",
    "last-30d": "Last 30 days",
}


def resolve_date_range(args):
    if args.start_date and args.end_date:
        return date.fromisoformat(args.start_date), date.fromisoformat(args.end_date)

    today = datetime.now(timezone.utc).date()
    preset = args.preset or "ytd"

    if preset == "ytd":
        return date(today.year, 1, 1), today
    if preset == "last-30d":
        return today - timedelta(days=30), today

    quarter = (today.month - 1) // 3
    q_start_month = quarter * 3 + 1

    if preset == "current-quarter":
        return date(today.year, q_start_month, 1), today

    if preset == "prev-quarter":
        if quarter == 0:
            return date(today.year - 1, 10, 1), date(today.year - 1, 12, 31)
        prev_start_month = (quarter - 1) * 3 + 1
        end_month = prev_start_month + 2
        if end_month in (4, 6, 9, 11):
            end_day = 30
        elif end_month == 2:
            end_day = 28
        else:
            end_day = 31
        return date(today.year, prev_start_month, 1), date(today.year, end_month, end_day)

    print(f"Unknown preset: {preset}", file=sys.stderr)
    sys.exit(1)


def run_script(script, args_list, output_file=None, timeout=600):
    """Run a child script. A non-zero exit does not replace an existing output file."""
    cmd = [sys.executable, os.path.join(SCRIPT_DIR, script)] + args_list
    print(f"\n{'=' * 60}", file=sys.stderr)
    print(f"Running: {script} {' '.join(args_list)}", file=sys.stderr)
    print(f"{'=' * 60}", file=sys.stderr)

    if output_file:
        # stdout is the JSON document. stderr stays on the terminal so a long fetch shows progress.
        result = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, timeout=timeout)
        if result.returncode != 0 or not (result.stdout or "").strip():
            print(f"ERROR: {script} exited with code {result.returncode}", file=sys.stderr)
            return False
        with open(output_file, "w") as f:
            f.write(result.stdout)
        print(f"  -> Saved to {output_file}", file=sys.stderr)
        return True

    result = subprocess.run(cmd, timeout=timeout)
    if result.returncode != 0:
        print(f"ERROR: {script} exited with code {result.returncode}", file=sys.stderr)
        return False
    return True


def main():
    parser = argparse.ArgumentParser(
        description="Generate OKD insights report",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  python3 run_report.py --preset last-30d
  python3 run_report.py --skip-telemetry-fetch --preset ytd
  python3 run_report.py --offline --output /tmp/okd-insights-demo.html
""",
    )
    parser.add_argument("--preset", choices=list(PRESETS.keys()), default="ytd")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--skip-fetch", action="store_true")
    parser.add_argument(
        "--skip-telemetry-fetch",
        action="store_true",
        help="Reuse committed data/telemetry.json (CI without Snowflake SSO)",
    )
    parser.add_argument("--offline", action="store_true",
                        help="Use fixtures/tests/fixtures data only")
    parser.add_argument("--data-dir")
    parser.add_argument("--output")
    args = parser.parse_args()

    start, end = resolve_date_range(args)
    # Releases fetch must cover the previous calendar quarter so Summary tiles
    # (accepted-stable / acceptance rate) are not empty in Jan–Mar YTD builds.
    sys.path.insert(0, SCRIPT_DIR)
    from report_data import (  # noqa: E402 — after SCRIPT_DIR is on path
        TELEMETRY_STALE_DAYS,
        fetch_start_covering_previous_quarter,
        telemetry_age_days,
        telemetry_is_stale,
    )

    fetch_start = fetch_start_covering_previous_quarter(start, end)
    data_dir = args.data_dir or os.path.join(SCRIPT_DIR, "data")
    if args.offline:
        data_dir = args.data_dir or os.path.join(SCRIPT_DIR, "tests", "fixtures")
        args.skip_fetch = True
    os.makedirs(data_dir, exist_ok=True)

    print("OKD Insights Report Generator", file=sys.stderr)
    print(f"Date range: {start} to {end}", file=sys.stderr)
    if fetch_start < start:
        print(
            f"Release fetch expands to {fetch_start} (covers previous calendar quarter)",
            file=sys.stderr,
        )

    okd_path = os.path.join(data_dir, "okd_releases.json")
    telemetry_path = os.path.join(data_dir, "telemetry.json")
    github_path = os.path.join(data_dir, "github_health.json")

    if not args.skip_fetch:
        report_date_args = ["--start-date", start.isoformat(), "--end-date", end.isoformat()]
        release_args = [
            "--start-date", fetch_start.isoformat(),
            "--end-date", end.isoformat(),
            "--report-start", start.isoformat(),
        ]
        if not run_script("fetch_releases.py", release_args, okd_path, timeout=900):
            sys.exit(1)
        if args.skip_telemetry_fetch:
            if not os.path.exists(telemetry_path):
                print(
                    f"ERROR: --skip-telemetry-fetch requires {telemetry_path}. "
                    "Refresh locally with fetch_telemetry.py (SSO) and commit that file.",
                    file=sys.stderr,
                )
                sys.exit(1)
            print(f"Reusing committed telemetry snapshot: {telemetry_path}", file=sys.stderr)
            try:
                import json

                doc = json.loads(open(telemetry_path).read())
                snap = doc.get("snapshot_at") if isinstance(doc, dict) else None
                age = telemetry_age_days(snap)
                if telemetry_is_stale(snap):
                    if age is None:
                        print(
                            "WARNING: telemetry snapshot_at is missing or unparseable; "
                            "treating as stale. Refresh with local Snowflake SSO. "
                            "Continuing with the committed snapshot.",
                            file=sys.stderr,
                        )
                    else:
                        print(
                            f"WARNING: telemetry snapshot_at={snap} is {age} days old "
                            f"(>{TELEMETRY_STALE_DAYS}). Refresh with local Snowflake SSO. "
                            "Continuing with the committed snapshot.",
                            file=sys.stderr,
                        )
            except Exception as exc:  # noqa: BLE001 — warn only; do not fail publish
                print(f"WARNING: could not check telemetry freshness: {exc}", file=sys.stderr)
        elif not run_script("fetch_telemetry.py", report_date_args, telemetry_path):
            sys.exit(1)
        if not run_script("fetch_github_health.py", report_date_args, github_path, timeout=600):
            sys.exit(1)

    if not os.path.exists(okd_path):
        print(f"\nERROR: {okd_path} not found.", file=sys.stderr)
        sys.exit(1)

    charts_dir = os.path.join(REPO_ROOT, "public", "charts")
    os.makedirs(charts_dir, exist_ok=True)

    chart_args = ["--data-dir", data_dir, "--output-dir", charts_dir]
    if not run_script("generate_charts.py", chart_args):
        sys.exit(1)

    report_out = args.output or os.path.join(REPO_ROOT, "public", "index.html")
    report_args = ["--data-dir", data_dir, "--charts-dir", charts_dir, "--output", report_out]
    if not run_script("build_html_report.py", report_args):
        sys.exit(1)
    print("\nDone.", file=sys.stderr)


if __name__ == "__main__":
    main()
