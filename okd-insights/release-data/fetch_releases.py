#!/usr/bin/env python3
"""Fetch OKD releases from every stream the release controller currently lists."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone

from public_signals import attach_public_signals
from release_client import fetch_json, fetch_stream_releases

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

BASE_URL = "https://amd64.origin.releases.ci.openshift.org"
CATALOG_PATH = "/api/v1/releasestreams/all"


def classify_stream(stream_id: str) -> dict:
    """Assign a role from the stream id. Only N-scos-stable feeds cadence."""
    if re.fullmatch(r"\d+-scos-stable", stream_id):
        role, cadence, counts = "stable", True, True
    elif re.fullmatch(r"\d+-scos-next", stream_id):
        role, cadence, counts = "next", False, False
    elif stream_id.endswith("-nightly"):
        role, cadence, counts = "nightly", False, False
    elif re.fullmatch(r"\d+\.\d+\.\d+-0\.okd-scos", stream_id):
        role, cadence, counts = "ci", False, False
    elif stream_id == "4-stable":
        role, cadence, counts = "legacy", False, False
    else:
        role, cadence, counts = "other", False, False
    return {
        "id": stream_id,
        "role": role,
        "feeds_cadence": cadence,
        "feeds_counts": counts,
    }


def discover_stream_ids(base_url: str = BASE_URL) -> list[str]:
    """Return stream ids from the live catalog. Empty or failed catalogs raise."""
    catalog = fetch_json(f"{base_url}{CATALOG_PATH}")
    if not isinstance(catalog, dict) or not catalog:
        raise RuntimeError("release stream catalog was empty or not a JSON object")
    return sorted(str(stream_id) for stream_id in catalog.keys())


def main():
    parser = argparse.ArgumentParser(description="Fetch OKD multi-stream release data")
    parser.add_argument("--start-date", help="Fetch start YYYY-MM-DD (default: Jan 1 current year)")
    parser.add_argument("--end-date", help="End date YYYY-MM-DD (default: today)")
    parser.add_argument(
        "--report-start",
        help="Display report window start YYYY-MM-DD (defaults to --start-date). "
        "Tags between fetch start and report start are prior-context for Summary tiles.",
    )
    parser.add_argument("--base-url", default=BASE_URL)
    args = parser.parse_args()

    today = datetime.now(timezone.utc).date()
    start_date = date.fromisoformat(args.start_date) if args.start_date else date(today.year, 1, 1)
    end_date = date.fromisoformat(args.end_date) if args.end_date else today
    report_start = (
        date.fromisoformat(args.report_start) if args.report_start else start_date
    )

    try:
        stream_ids = discover_stream_ids(args.base_url)
    except Exception as e:
        print(f"ERROR: could not list release streams: {e}", file=sys.stderr)
        sys.exit(1)

    stream_defs = [classify_stream(sid) for sid in stream_ids]
    print(f"Fetch range: {start_date} to {end_date}", file=sys.stderr)
    if report_start != start_date:
        print(f"Report window start: {report_start}", file=sys.stderr)
    print(f"Streams: {[s['id'] for s in stream_defs]}", file=sys.stderr)

    by_stream: dict = {}
    coverage: list = []

    for sdef in stream_defs:
        sid = sdef["id"]
        print(f"\n=== Fetching stream {sid} ({sdef['role']}) ===", file=sys.stderr)
        releases, meta = fetch_stream_releases(
            args.base_url,
            sid,
            start_date,
            end_date,
            feeds_cadence=sdef["feeds_cadence"],
            fetch_detail=sdef["role"] in ("stable", "next", "legacy"),
            include_payload_facts=sdef["feeds_cadence"],
        )
        meta["role"] = sdef["role"]
        meta["feeds_cadence"] = sdef["feeds_cadence"]
        meta["feeds_counts"] = sdef["feeds_counts"]
        coverage.append(meta)
        by_stream[sid] = {
            "stream": sid,
            "role": sdef["role"],
            "feeds_cadence": sdef["feeds_cadence"],
            "feeds_counts": sdef["feeds_counts"],
            "releases": releases,
            "coverage": meta,
        }
        print(
            f"  -> {meta['status']}: {meta['tags_in_window']} in window "
            f"(of {meta['tags_seen']} tags)"
            + (f" error={meta['error']}" if meta.get("error") else ""),
            file=sys.stderr,
        )

    stable_ids = [s["id"] for s in stream_defs if s["feeds_cadence"]]
    stable_id = stable_ids[0] if stable_ids else (stream_defs[0]["id"] if stream_defs else "")
    stable_releases = []
    for sid in stable_ids:
        stable_releases.extend(by_stream.get(sid, {}).get("releases", []))

    doc = {
        "schema_version": 2,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "report_start_utc": report_start.isoformat(),
        "report_end_utc": end_date.isoformat(),
        "fetch_start_utc": start_date.isoformat(),
        "source": args.base_url,
        "stable_stream": stable_id,
        "stable_streams": stable_ids,
        "streams": by_stream,
        "coverage": coverage,
        "releases": stable_releases,
    }
    print("\n=== Public lead-time dates ===", file=sys.stderr)
    # Boot-image "updates in window" must use the display report window, not the
    # expanded fetch start used for previous-quarter Summary tiles.
    attach_public_signals(
        doc,
        stable_ids,
        args.base_url,
        report_start,
        end_date,
        os.path.join(SCRIPT_DIR, "data", "payload_facts_cache.json"),
    )
    print(json.dumps(doc, indent=2))


if __name__ == "__main__":
    main()
