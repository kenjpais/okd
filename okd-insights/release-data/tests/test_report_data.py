"""Offline unit tests for OKD insights report metrics."""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

import pytest

SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SCRIPT_DIR)

from config_loader import load_exceptions  # noqa: E402
from fetch_github_health import (  # noqa: E402
    _jira_auth_headers,
    evaluate_link,
    split_jira_mentions,
    build_quarter_insights,
    summarize_issue_activity,
)
from lead_times import boot_image_report, rebase_lead_time, scos_built_on, scos_lead_time  # noqa: E402
from fetch_releases import classify_stream  # noqa: E402
from release_client import (  # noqa: E402
    _window_tags,
    choose_created,
    created_from_name,
    publication_time_from_quay_tag,
    select_window_and_anchor,
)
from report_data import (  # noqa: E402
    _apply_classification,
    _classify_release,
    _enrich_releases,
    _parse_telemetry,
    build_line_status,
    group_small_operators,
    load_and_compute,
    nearest_rank_percentile,
    version_key,
)
from validate_data import (  # noqa: E402
    validate_acceptance_labelling,
    validate_distribution,
    validate_pass_vs_runs,
)
from build_html_report import (  # noqa: E402
    RECENT_DELIVERY_LIMIT,
    _backlog_words,
    build_html,
    latest_lead_row,
    recent_lead_rows,
    render_github_insights,
    render_lead_times,
)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


@pytest.fixture
def data_public():
    return load_and_compute(
        os.path.join(FIXTURES, "okd_releases.json"),
        github_path=os.path.join(FIXTURES, "github_health.json"),
    )


@pytest.fixture
def data_full():
    return load_and_compute(
        os.path.join(FIXTURES, "okd_releases.json"),
        telemetry_path=os.path.join(FIXTURES, "telemetry.json"),
        github_path=os.path.join(FIXTURES, "github_health.json"),
    )


def test_load_and_compute_offline(data_public):
    assert data_public["okd_summary"]["accepted"] == 4
    assert data_public["okd_summary"]["rejected"] == 1
    assert data_public["okd_summary"]["acceptance_rate"] == 80.0
    assert data_public["telemetry"] is None


def test_acceptance_per_stream(data_public):
    streams = {s["stream"]: s for s in data_public["stream_acceptance"]}
    assert "4-scos-stable" in streams
    assert streams["4-scos-stable"]["acceptance_rate"] == 80.0
    assert streams["4-scos-next"]["acceptance_rate"] == 50.0
    assert streams["4-scos-nightly"]["status"] == "unavailable"


def test_job_matrix_present(data_public):
    stable = next(s for s in data_public["stream_acceptance"] if s["stream"] == "4-scos-stable")
    jobs = stable["job_matrix"]["jobs"]
    assert any(j["job"] == "upgrade" and j["kind"] == "blocking" for j in jobs)
    assert any(j["job"] == "e2e" and j["kind"] == "informing" for j in jobs)
    upgrade = next(j for j in jobs if j["job"] == "upgrade" and j["kind"] == "blocking")
    assert upgrade.get("sample_urls")  # still collected for internals; not published
    html = build_html(data_public)
    streams_html = html[html.find('id="streams"'):html.find('id="leadtimes"')]
    assert "<th>Links</th>" not in streams_html
    assert "prow.ci.openshift.org" not in streams_html
    assert f'href="{upgrade["sample_urls"][0]}"' not in streams_html
    assert ">upgrade<" in streams_html or ">upgrade</td>" in streams_html


def test_cadence_per_version_not_interleaved(data_public):
    """4.21 and 4.22 gaps must not be mixed into one series incorrectly."""
    per = {r["version"]: r for r in data_public["okd_cadence"]["per_stream"]}
    assert "4.21" in per
    assert "4.22" in per
    # 4.21: Apr17 -> May7 = 20 days (one gap between two accepted regular_stable)
    assert per["4.21"]["n"] == 1
    assert per["4.21"]["values"] == [20]
    # 4.22: May11 -> May21 = 10 days (Rejected ignored for cadence)
    assert per["4.22"]["values"] == [10]


def test_upgrade_successes_exceed_paths_not_rendered_as_ratio(data_public):
    r = next(x for x in data_public["okd_releases"] if x["name"] == "4.21.0-okd-scos.10")
    assert r["upgrades"]["successful_runs"] == 15
    assert r["upgrades"]["unique_paths_observed"] == 11
    html = build_html(data_public)
    assert "15/11" not in html
    assert "Successful runs" not in html
    assert "Stable stream inventory" not in html


def test_scos_lead_time_comes_from_the_build_name(data_public):
    scos = data_public["scos_lead"]
    assert scos["status"] == "ok"
    by_build = {row["scos_build"]: row for row in scos["rows"]}
    april = by_build["419.94.202604150000-0"]
    assert april["first_stable"] == "4.21.0-okd-scos.11"
    assert april["days_to_stable"] == 22
    assert april["first_confirmed"] is True
    oldest = by_build["419.94.202604010000-0"]
    assert oldest["first_confirmed"] is False
    assert oldest["days_to_stable"] is None


def test_rebase_days_stay_blank_without_a_publish_time(data_public):
    rebase = data_public["rebase_lead"]
    assert rebase["status"] == "unavailable"
    assert rebase["rows"]
    assert all(row["days_to_stable"] is None for row in rebase["rows"])


def test_minor_classification():
    assert _classify_release("4.22.0-okd-scos.0", "Accepted", []) == "minor"
    assert _classify_release("4.22.0-okd-scos.2", "Accepted", []) == "regular_stable"


def test_percentiles_nearest_rank():
    values = [4, 5, 6, 9, 12, 17, 20]
    assert nearest_rank_percentile(values, 50) == 9
    assert nearest_rank_percentile(values, 75) == 17
    assert nearest_rank_percentile(values, 90) == 20


def test_distribution_validation():
    assert validate_distribution([40, 30, 10], 80, "versions")["status"] == "pass"
    assert validate_distribution([40, 30, 10], 70, "versions")["status"] == "warning"


def test_pass_vs_runs_validation():
    assert validate_pass_vs_runs(15, 11, "x")["status"] == "warning"
    assert validate_pass_vs_runs(5, 11, "x")["status"] == "pass"


def test_acceptance_labelling_does_not_warn_without_candidates():
    assert validate_acceptance_labelling(False)["status"] == "pass"
    assert validate_pass_vs_runs(15, 11, "x")["status"] == "warning"


def test_html_builds_public(data_public):
    html = build_html(data_public)
    assert "Metric dictionary" in html
    assert "Acceptance by stream" in html
    assert "Release-critical blockers" in html
    assert "Data quality" in html
    assert "Stable tag acceptance" in html
    assert "Component Delivery" in html
    assert "Rebase &amp; SCOS" not in html
    assert "omitted from the public" not in html
    assert "Gap P50" not in html
    assert 'class="stat-value green"' in html
    assert "openDefinition" in html
    assert 'class="stat-value" class=' not in html
    assert "version line" in html
    assert "Gap index" not in html
    assert "Date in the build name" in html
    assert "View all SCOS delivery records" in html
    # Public fixture has no telemetry; trends section is absent with the whole tab empty-state.
    assert data_public["telemetry"] is None


def test_html_builds_full_with_operators(data_full):
    assert data_full["telemetry"] is not None
    html = build_html(data_full)
    assert "Operator popularity" in html
    assert "community-sample-operator" in html
    assert "On 5.0" in html
    assert "Adoption cohorts" not in html
    assert "Observed in period" not in html
    assert "Avg nodes" not in html
    assert "Median nodes" not in html
    assert "Telemetry trends — last 12 months" in html
    assert "Older-version share" in html
    assert "5.x-or-newer share" in html
    assert "Operator spikes detected" in html
    assert "Current snapshot" in html
    assert "Twelve-month telemetry questions" not in html
    assert "Others" in html
    assert "omitted from the public" not in html
    # Payload may still carry legacy cohort fields; the UI no longer renders them.
    assert data_full["telemetry"]["adoption"]["30d"]["share"] == 10.0


def test_snapshot_versions_sum(data_full):
    versions = data_full["telemetry"]["versions"]
    total = sum(c for _, c in versions)
    assert total == data_full["telemetry"]["active_reporting_clusters"]
    # Last trend point must match the snapshot denominator when both are present.
    last = data_full["telemetry"]["trends"]["points"][-1]
    assert last["active_reporting_clusters"] == data_full["telemetry"]["active_reporting_clusters"]


def test_github_blockers(data_public):
    assert data_public["github"]["blockers"]["open_count"] == 1
    assert "by_class" not in data_public["github"]["blockers"]
    assert "timeseries" not in data_public["github"]["blockers"]


def test_github_issue_activity_is_scoped_to_the_reporting_period():
    items = [
        {"created_at": "2026-03-15T00:00:00Z", "closed_at": "2026-04-11T00:00:00Z", "labels": ["bug"]},
        {"created_at": "2026-04-10T00:00:00Z", "closed_at": "2026-04-20T00:00:00Z", "labels": []},
        {"created_at": "2026-05-01T00:00:00Z", "closed_at": None, "labels": ["needs-info"]},
    ]
    activity = summarize_issue_activity(items, date(2026, 4, 1), date(2026, 4, 30))
    assert activity["opened_in_window"] == 1
    assert activity["closed_in_window"] == 2
    assert activity["net_issue_change"] == -1
    assert activity["avg_resolution_days"] == 18.5
    assert activity["median_resolution_days"] == 18.5
    assert activity["resolved_within_30d_share"] == 100.0
    assert activity["opened"] == 1
    assert activity["closed"] == 2
    assert activity["net_backlog_change"] == -1
    assert activity["avg_resolve_days"] == 18.5
    assert activity["unlabeled_needs_info_share"] == 100.0  # the one opened in April is unlabeled
    assert activity["still_open_from_period"] == 0


def test_github_quarter_insights_includes_previous_quarter_without_deltas():
    items = [
        {
            "created_at": "2026-01-10T00:00:00Z",
            "closed_at": "2026-01-20T00:00:00Z",
            "labels": ["bug"],
            "state": "closed",
        },
        {
            "created_at": "2026-02-01T00:00:00Z",
            "closed_at": "2026-04-15T00:00:00Z",
            "labels": ["needs-info"],
            "state": "closed",
        },
        {
            "created_at": "2026-04-05T00:00:00Z",
            "closed_at": "2026-04-25T00:00:00Z",
            "labels": [],
            "state": "closed",
        },
        {
            "created_at": "2026-05-10T00:00:00Z",
            "closed_at": None,
            "labels": ["okd"],
            "state": "open",
        },
        {
            "created_at": "2026-03-01T00:00:00Z",
            "closed_at": "2026-05-01T00:00:00Z",
            "labels": ["bug"],
            "state": "closed",
        },
    ]
    q = build_quarter_insights(items, date(2026, 6, 30))
    this_q = q["this_quarter"]
    prev_q = q["previous_quarter"]
    assert "vs_previous_quarter" not in q
    assert this_q["label"] == "Q2 2026"
    assert this_q["partial"] is False
    assert this_q["opened"] == 2
    assert this_q["closed"] == 3
    assert this_q["net_backlog_change"] == -1
    assert this_q["still_open_from_period"] == 1
    assert this_q["unlabeled_needs_info_share"] == 50.0
    assert this_q["avg_resolve_days"] == 51.3
    assert prev_q["label"] == "Q1 2026"
    assert prev_q["opened"] == 3
    assert prev_q["closed"] == 1
    assert prev_q["still_open_from_period"] == 2
    assert prev_q["unlabeled_needs_info_share"] == pytest.approx(33.3, abs=0.1)


JIRA_PATTERN = r"[A-Z][A-Z0-9]+-\d+"


def _tag(name, created, phase="Accepted", anchor=False, error=None):
    row = {
        "name": name,
        "phase": phase,
        "created": created,
        "anchor_only": anchor,
        "components": [],
        "blockingJobs": {},
        "informingJobs": {},
        "upgrades": {},
    }
    if error:
        row["error"] = error
        row["date_status"] = "unavailable"
    return row


def _line_map(rows, end, exceptions=None):
    releases = _apply_classification(_enrich_releases(rows, is_okd=True), [])
    status = build_line_status(releases, end, exceptions or [])
    return {row["version"]: row for row in status}


def test_lines_keep_separate_finished_gaps_and_exclude_the_open_wait():
    rows = [
        _tag("4.22.0-okd-scos.1", "2026-05-01T00:00:00Z"),
        _tag("4.22.0-okd-scos.2", "2026-05-11T00:00:00Z"),
        _tag("5.0.0-okd-scos.0", "2026-06-01T00:00:00Z"),
        _tag("5.0.0-okd-scos.1", "2026-06-04T00:00:00Z"),
        _tag("5.0.0-okd-scos.2", "2026-07-04T00:00:00Z"),
    ]
    lines = _line_map(rows, date(2026, 8, 1))
    assert lines["4.22"]["gaps"] == [10]
    assert lines["4.22"]["p50"] == 10
    assert lines["4.22"]["days_since_last"] == 82
    assert 82 not in lines["4.22"]["gaps"]
    assert lines["5.0"]["gaps"] == [3, 30]
    assert lines["5.0"]["p50"] == 3
    assert lines["4.22"]["p50"] != lines["5.0"]["p50"]


def test_anchor_before_the_window_starts_the_unfinished_wait_only():
    lines = _line_map(
        [_tag("4.22.0-okd-scos.10", "2026-08-01T00:00:00Z", anchor=True)],
        date(2026, 11, 18),
    )
    assert lines["4.22"]["n"] == 0
    assert lines["4.22"]["gaps"] == []
    assert lines["4.22"]["p50"] is None
    assert lines["4.22"]["days_since_last"] == (date(2026, 11, 18) - date(2026, 8, 1)).days


def test_detail_error_stays_visible_without_an_invented_date(tmp_path):
    doc = {
        "schema_version": 2,
        "generated_at_utc": "2026-11-18T00:00:00Z",
        "report_start_utc": "2026-10-01",
        "report_end_utc": "2026-11-18",
        "streams": {
            "4-scos-stable": {
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "releases": [{
                    "name": "4.22.0-okd-scos.10",
                    "phase": "Accepted",
                    "created": "",
                    "date_status": "unavailable",
                    "error": "HTTP Error 500",
                }],
            }
        },
    }
    path = tmp_path / "okd_releases.json"
    path.write_text(json.dumps(doc))
    data = load_and_compute(str(path))
    rel = data["okd_releases"][0]
    assert rel["name"] == "4.22.0-okd-scos.10"
    assert rel["created"] == ""
    assert rel["created_date"] is None
    assert rel["date_status"] == "unavailable"
    # Undated releases stay in the model; Inventory no longer surfaces them in HTML.
    html = build_html(data)
    assert "Inventory" not in html
    assert data["okd_summary"]["accepted"] == 1


def test_handoffs_do_not_create_cross_line_gaps():
    rows = [
        _tag("4.20.0-okd-scos.17", "2026-01-12T00:00:00Z"),
        _tag("4.21.0-okd-scos.0", "2026-01-16T00:00:00Z"),
        _tag("4.21.0-okd-scos.11", "2026-05-07T00:00:00Z"),
        _tag("4.22.0-okd-scos.0", "2026-05-11T00:00:00Z"),
        _tag("4.22.0-okd-scos.10", "2026-09-09T00:00:00Z"),
        _tag("5.0.0-okd-scos.0", "2026-09-17T00:00:00Z"),
    ]
    lines = _line_map(rows, date(2026, 11, 18))
    assert 4 not in lines["4.20"]["gaps"]
    assert 4 not in lines["4.21"]["gaps"]
    assert 8 not in lines["4.22"]["gaps"]
    assert "4.21 replaced 4.20" in lines["4.20"]["note"]
    assert "4.20.0-okd-scos.17" in lines["4.20"]["note"]
    assert "4.22 replaced 4.21" in lines["4.21"]["note"]
    assert "5.0 replaced 4.22" in lines["4.22"]["note"]
    assert "4.22.0-okd-scos.10" in lines["4.22"]["note"]
    assert "5.0.0-okd-scos.0" in lines["4.22"]["note"]
    assert lines["5.0"]["status"] == "active"


def test_older_line_that_ships_again_stays_active():
    rows = [
        _tag("4.22.0-okd-scos.10", "2026-09-09T00:00:00Z"),
        _tag("5.0.0-okd-scos.0", "2026-09-17T00:00:00Z"),
        _tag("4.22.0-okd-scos.11", "2026-10-01T00:00:00Z"),
    ]
    exception = [{
        "stream_version": "4.22",
        "gap_start": "2026-09-09",
        "reason": "stable updates moved to 5.0",
        "owner": "release-eng",
    }]
    lines = _line_map(rows, date(2026, 11, 18), exception)
    assert lines["4.22"]["status"] == "active"
    assert lines["4.22"]["note"] == ""


def test_version_sorts_numerically():
    assert version_key("4.9") < version_key("4.22") < version_key("5.0")
    lines = _line_map(
        [
            _tag("4.22.0-okd-scos.0", "2026-05-11T00:00:00Z"),
            _tag("4.9.0-okd-scos.1", "2026-01-02T00:00:00Z"),
        ],
        date(2026, 6, 1),
    )
    assert list(lines) == ["4.9", "4.22"]


def test_missing_successor_date_says_unavailable():
    lines = _line_map(
        [
            _tag("4.22.0-okd-scos.10", "2026-09-09T00:00:00Z"),
            _tag("5.0.0-okd-scos.0", "", error="HTTP Error 500"),
        ],
        date(2026, 11, 18),
    )
    assert lines["4.22"]["note"] == "A newer line exists and its date is unavailable."
    assert lines["4.22"]["gaps"] == []


def test_written_422_exception_replaces_the_automatic_sentence():
    recorded = next(row for row in load_exceptions() if row.get("stream_version") == "4.22")
    assert str(recorded["gap_start"])[:10] == "2026-09-09"
    assert recorded["reason"] == "stable updates moved to 5.0"
    lines = _line_map(
        [
            _tag("4.20.0-okd-scos.17", "2026-01-12T00:00:00Z"),
            _tag("4.21.0-okd-scos.0", "2026-01-16T00:00:00Z"),
            _tag("4.22.0-okd-scos.10", "2026-09-09T00:00:00Z"),
            _tag("5.0.0-okd-scos.0", "2026-09-17T00:00:00Z"),
        ],
        date(2026, 11, 18),
        [recorded],
    )
    assert lines["4.22"]["note"] == "stable updates moved to 5.0"
    assert "5.0 replaced 4.22" not in lines["4.22"]["note"]
    assert "4.21 replaced 4.20" in lines["4.20"]["note"]
    assert "4.22 replaced 4.21" in lines["4.21"]["note"]


def test_fixture_422_predates_the_recorded_stop(data_public):
    row = next(item for item in data_public["line_status"] if item["version"] == "4.22")
    assert row["gaps"] == [10]
    assert row["p50"] == 10
    assert row["days_since_last"] not in row["gaps"]
    assert row["note"] != "stable updates moved to 5.0"
    # Fixture: three regular_stable + one minor new-line-start = four accepted stable.
    assert data_public["accepted_stable_count"] == 4
    assert any(
        r["name"] == "4.22.0-okd-scos.0" and r["release_class"] == "minor"
        for r in data_public["okd_releases"]
    )


def test_rejected_payload_is_not_regular_stable():
    assert _classify_release("4.21.0-okd-scos.8", "Rejected", []) == "rejected"
    assert _classify_release("4.22.0-okd-scos.0", "Rejected", []) == "rejected"
    assert _classify_release("4.22.0-okd-scos.2", "Accepted", []) == "regular_stable"


def test_jira_keys_are_structured_only_in_the_form_or_browse_url():
    structured, text_only = split_jira_mentions(
        "CVE-2026-98432 and RHSA-2026:99 and OCPBUGS-9",
        "Body mentions OCPBUGS-1 plus CVE-2026-1.",
        JIRA_PATTERN,
    )
    assert structured == []
    assert "OCPBUGS-9" in text_only
    assert "OCPBUGS-1" in text_only
    assert all(not key.startswith(("CVE-", "RHSA-")) for key in structured + text_only)

    structured, text_only = split_jira_mentions(
        "",
        "### Jira\nOCPBUGS-42\n### Notes\nSPLAT-7",
        JIRA_PATTERN,
    )
    assert structured == ["OCPBUGS-42"]
    assert text_only == ["SPLAT-7"]

    structured, text_only = split_jira_mentions(
        "",
        "See https://issues.redhat.com/browse/CNTRLPLANE-8 and also OCPBUGS-3.",
        JIRA_PATTERN,
    )
    assert structured == ["CNTRLPLANE-8"]
    assert text_only == ["OCPBUGS-3"]

    github = "https://github.com/okd-project/okd/issues/1"
    assert evaluate_link(
        structured=False, credentials_available=True, issue_found=True,
        remote_urls=[github], github_url=github, approved=False,
    ) == "text_only"
    assert evaluate_link(
        structured=True, credentials_available=False, issue_found=False,
        remote_urls=[], github_url=github, approved=False,
    ) == "verification_unavailable"
    assert evaluate_link(
        structured=True, credentials_available=True, issue_found=True,
        remote_urls=[github], github_url=github, approved=False,
    ) == "verified_remotelink"
    assert evaluate_link(
        structured=True, credentials_available=True, issue_found=True,
        remote_urls=[], github_url=github, approved=False,
    ) == "verified_public_issue"
    assert evaluate_link(
        structured=True, credentials_available=True, issue_found=False,
        remote_urls=[], github_url=github, approved=True,
    ) == "verified_approval"


def _lead_release(name, created, k8s, coreos, phase="Accepted"):
    return {
        "name": name,
        "stream": "4-scos-stable",
        "phase": phase,
        "created_date": date.fromisoformat(created),
        "k8s_version": k8s,
        "coreos_build": coreos,
        "read_ok": True,
    }


def test_public_dates_measure_the_wait_until_the_first_stable_release():
    assert scos_built_on("10.0.20260428-0") == date(2026, 4, 28)
    assert scos_built_on("10.0.20260430-0") == date(2026, 4, 30)
    assert scos_built_on("419.94.202604011200-0") == date(2026, 4, 1)
    assert scos_built_on("latest") is None

    first = _lead_release("4.22.0-okd-scos.0", "2026-05-11", "v1.35.4", "10.0.20260428-0")
    later = _lead_release("4.22.0-okd-scos.1", "2026-05-21", "v1.35.4", "10.0.20260428-0")
    rejected = _lead_release("4.22.0-okd-scos.rc", "2026-05-01", "v1.35.4", "10.0.20260428-0", phase="Rejected")
    releases = [rejected, later, first]

    scos = scos_lead_time(releases, [], scan_complete=True)
    assert scos["rows"][0]["first_stable"] == "4.22.0-okd-scos.0"
    assert scos["rows"][0]["days_to_stable"] == 13
    assert scos["rows"][0]["source"] == "Date in the build name"

    rebase = rebase_lead_time(releases, {"1.35.4": "2026-04-15T21:54:01Z"}, [], scan_complete=True)
    assert rebase["rows"][0]["days_to_stable"] == 26
    assert rebase["rows"][0]["first_stable"] == "4.22.0-okd-scos.0"

    missing = rebase_lead_time(releases, {}, [], scan_complete=True)
    assert missing["status"] == "unavailable"
    assert missing["rows"][0]["days_to_stable"] is None

    corrected = rebase_lead_time(
        releases,
        {"1.35.4": "2026-04-15T21:54:01Z"},
        [{"kubernetes_version": "v1.35.4", "rebase_ready_at_utc": "2026-05-01T00:00:00Z"}],
        scan_complete=True,
    )
    assert corrected["rows"][0]["days_to_stable"] == 10
    assert corrected["rows"][0]["source"] == "Reviewed note"

    unconfirmed = scos_lead_time([first], [], scan_complete=False)
    assert unconfirmed["rows"][0]["first_confirmed"] is False
    assert unconfirmed["rows"][0]["days_to_stable"] is None


def test_boot_image_compares_scos_with_rhel():
    report = boot_image_report(
        [
            {
                "id": "scos",
                "label": "CentOS Stream CoreOS",
                "path": "data/data/coreos/scos.json",
                "build": "10.0.20261014-0",
                "commits": ["2025-11-13T09:35:53Z", "2026-10-16T17:29:47Z"],
            },
            {
                "id": "rhel10",
                "label": "RHEL 10",
                "path": "data/data/coreos/coreos-rhel-10.json",
                "build": "10.2.20261108-0",
                "commits": ["2026-04-29T03:35:21Z", "2026-11-11T15:04:22Z"],
            },
        ],
        date(2026, 10, 20),
        date(2026, 11, 19),
    )
    by_id = {row["id"]: row for row in report["rows"]}
    assert by_id["scos"]["days_since"] == (date(2026, 11, 19) - date(2026, 10, 16)).days
    assert by_id["scos"]["gap_days"] == (date(2026, 10, 16) - date(2025, 11, 13)).days
    assert by_id["scos"]["updates_in_window"] == 0
    assert by_id["rhel10"]["updates_in_window"] == 1
    assert "2026-10-16" in report["reading"]
    assert "2026-11-11" in report["reading"]


def test_public_jira_does_not_need_a_token(monkeypatch):
    monkeypatch.delenv("JIRA_API_TOKEN", raising=False)
    monkeypatch.delenv("JIRA_EMAIL", raising=False)
    base, headers = _jira_auth_headers()
    assert base == "https://issues.redhat.com"
    assert "Authorization" not in headers


def test_pre_window_anchor_is_kept_only_when_the_window_is_empty():
    kept = select_window_and_anchor(
        [
            {"name": "4.22.0-okd-scos.9", "phase": "Accepted", "created": "2026-08-01T00:00:00Z"},
            {"name": "4.22.0-okd-scos.10", "phase": "Accepted", "created": "", "error": "HTTP Error 500"},
        ],
        date(2026, 10, 1),
        date(2026, 11, 18),
        feeds_cadence=True,
    )
    by_name = {row["name"]: row for row in kept}
    assert by_name["4.22.0-okd-scos.10"]["created"] == ""
    assert by_name["4.22.0-okd-scos.10"]["date_status"] == "unavailable"
    assert by_name["4.22.0-okd-scos.10"]["anchor_only"] is False
    assert by_name["4.22.0-okd-scos.9"]["anchor_only"] is True


def test_small_operators_are_grouped():
    ranked = group_small_operators([
        {"name": "openshift-gitops-operator", "cluster_count": 20, "share": 25.0},
        {"name": "community-sample-operator", "cluster_count": 8, "share": 10.0},
        {"name": "rare-operator", "cluster_count": 2, "share": 2.5},
        {"name": "also-rare", "cluster_count": 1, "share": 1.2},
    ])
    assert [row["name"] for row in ranked] == [
        "openshift-gitops-operator",
        "community-sample-operator",
        "Other",
    ]
    assert ranked[-1]["cluster_count"] == 3


def test_failed_telemetry_is_unavailable_rather_than_zero():
    parsed = _parse_telemetry({"status": "unavailable", "reason": "snow failed"})
    assert parsed["status"] == "unavailable"
    assert "active_reporting_clusters" not in parsed


def test_stream_roles_come_from_the_id():
    assert classify_stream("4-scos-stable")["feeds_cadence"] is True
    assert classify_stream("5-scos-stable")["feeds_cadence"] is True
    assert classify_stream("5-scos-next")["role"] == "next"
    assert classify_stream("5-scos-next")["feeds_cadence"] is False
    assert classify_stream("4.22.0-0.okd-scos-nightly")["role"] == "nightly"
    assert classify_stream("4.22.0-0.okd-scos")["role"] == "ci"
    assert classify_stream("4-stable")["role"] == "legacy"
    assert classify_stream("4-stable")["feeds_cadence"] is False


def test_blocker_zero_shows_count_on_executive(data_full):
    data_full["github"]["blockers"]["open_count"] = 0
    html = build_html(data_full)
    exec_html = html[html.find('id="executive"'):html.find('id="predictability"')]
    assert "No blockers found by current rules" not in exec_html
    assert "Release-critical blockers" in exec_html
    assert "Open blockers" not in exec_html
    assert "0 issues matched the release-critical rule" not in exec_html


def test_every_stable_stream_keeps_its_own_line(tmp_path):
    doc = {
        "schema_version": 2,
        "generated_at_utc": "2026-11-18T00:00:00Z",
        "report_start_utc": "2026-08-01",
        "report_end_utc": "2026-11-18",
        "stable_stream": "4-scos-stable",
        "streams": {
            "4-scos-stable": {
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "releases": [
                    _tag("4.22.0-okd-scos.9", "2026-08-01T00:00:00Z"),
                    _tag("4.22.0-okd-scos.10", "2026-09-09T00:00:00Z"),
                ],
            },
            "5-scos-stable": {
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "releases": [
                    _tag("5.0.0-okd-scos.0", "2026-09-17T00:00:00Z"),
                    _tag("5.0.0-okd-scos.1", "2026-10-01T00:00:00Z"),
                ],
            },
            "4-stable": {
                "role": "legacy",
                "feeds_cadence": False,
                "feeds_counts": False,
                "releases": [
                    _tag("4.15.0-0.okd-2026-08-01-000000", "2026-08-01T00:00:00Z"),
                ],
            },
        },
    }
    path = tmp_path / "okd_releases.json"
    path.write_text(json.dumps(doc))
    data = load_and_compute(str(path))
    lines = {row["version"]: row for row in data["line_status"]}
    assert list(lines) == ["4.22", "5.0"]
    assert lines["4.22"]["gaps"] == [39]
    assert lines["5.0"]["gaps"] == [14]
    assert lines["4.22"]["p50"] == 39
    assert lines["5.0"]["p50"] == 14
    assert lines["4.22"]["days_since_last"] not in lines["4.22"]["gaps"]
    assert lines["4.22"]["note"] == "stable updates moved to 5.0"
    html = build_html(data)
    assert "Gap P50" not in html
    assert "Exception ledger" not in html
    assert "Delay reason" not in html
    pred = html[html.find('id="predictability"'):html.find('id="streams"')]
    assert "<th>Note</th>" not in pred
    assert "Explained" not in pred
    assert 'onclick="showTab(\'blockers\')"' not in pred
    assert ">Blockers<" not in html
    assert 'data-tab="blockers"' not in html
    start = html.index(">4.22<")
    row = html[start:html.index("</tr>", start)]
    assert "Retired" in row
    # Days since release (70) is shown in the merged cadence table but is not a completed interval.
    assert lines["4.22"]["days_since_last"] == 70
    assert 70 not in lines["4.22"]["gaps"]


def test_publication_time_fills_a_missing_controller_date():
    assert publication_time_from_quay_tag({"start_ts": 1788944152}) == "2026-09-09T08:55:52Z"
    assert publication_time_from_quay_tag({"start_ts": 0}) == ""
    assert created_from_name("4.22.0-0.okd-scos-2026-10-15-111300") == "2026-10-15T11:13:00Z"
    assert created_from_name("4.22.0-okd-scos.10") == ""
    created, source = choose_created({
        "release-controller": "0001-01-01T00:00:00Z",
        "quay": "2026-09-09T08:55:52Z",
        "tag-name": "",
    })
    assert created == "2026-09-09T08:55:52Z"
    assert source == "quay"
    created, source = choose_created({
        "release-controller": "2026-09-09T08:47:05Z",
        "quay": "2026-09-09T08:55:52Z",
    })
    assert created == "2026-09-09T08:47:05Z"
    assert source == "release-controller"


def test_known_dates_keep_the_window_and_one_older_anchor():
    older = _window_tags(
        [
            {"name": "4.22.0-okd-scos.10", "phase": "Accepted"},
            {"name": "4.22.0-okd-scos.9", "phase": "Accepted"},
            {"name": "4.15.0-0.okd-2024-03-10-010116", "phase": "Accepted"},
        ],
        {
            "4.22.0-okd-scos.10": "2026-09-09T08:55:52Z",
            "4.22.0-okd-scos.9": "2026-08-20T00:00:00Z",
        },
        date(2026, 10, 20),
        date(2026, 11, 19),
        feeds_cadence=True,
    )
    assert [tag["name"] for tag, _created, _source, _anchor in older] == ["4.22.0-okd-scos.10"]
    assert older[0][3] is True

    current = _window_tags(
        [
            {"name": "5.0.0-okd-scos.6", "phase": "Accepted"},
            {"name": "5.0.0-okd-scos.4", "phase": "Accepted"},
            {"name": "4.22.0-0.okd-scos-2026-11-02-120000", "phase": "Accepted"},
        ],
        {
            "5.0.0-okd-scos.6": "2026-11-09T22:38:27Z",
            "5.0.0-okd-scos.4": "2026-10-01T00:00:00Z",
        },
        date(2026, 10, 20),
        date(2026, 11, 19),
        feeds_cadence=True,
    )
    by_name = {tag["name"]: (created, anchor) for tag, created, _source, anchor in current}
    assert by_name["5.0.0-okd-scos.6"] == ("2026-11-09T22:38:27Z", False)
    assert "5.0.0-okd-scos.4" not in by_name
    assert by_name["4.22.0-0.okd-scos-2026-11-02-120000"][0] == "2026-11-02T12:00:00Z"


def test_missing_detail_does_not_render_zero_upgrade_runs(tmp_path):
    doc = {
        "schema_version": 2,
        "generated_at_utc": "2026-11-18T00:00:00Z",
        "report_start_utc": "2026-10-20",
        "report_end_utc": "2026-11-19",
        "streams": {
            "5-scos-stable": {
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "releases": [{
                    "name": "5.0.0-okd-scos.6",
                    "phase": "Accepted",
                    "created": "2026-11-09T22:38:27Z",
                    "date_status": "ok",
                    "date_source": "quay",
                    "detail_ok": False,
                    "upgrades_status": "unavailable",
                    "error": "HTTP Error 500: Internal Server Error",
                    "components": [{"name": "Kubernetes", "version": "v1.36.0"}],
                    "upgrades": {
                        "unique_paths_observed": 0, "successful_runs": 0,
                        "failed_runs": 0, "total_runs": 0,
                    },
                }],
            }
        },
    }
    path = tmp_path / "okd_releases.json"
    path.write_text(json.dumps(doc))
    data = load_and_compute(str(path))
    html = build_html(data)
    assert "Inventory" not in html
    assert "Stable stream inventory" not in html
    assert "Successful runs" not in html
    assert data["data_quality"]["status"] == "warning"
    health = {row["id"]: row for row in data["source_health"]}
    assert health["releases"]["status"] == "ready"
    assert health["upgrade_tests"]["status"] == "unavailable"
    assert "oc adm release info --changelog" in health["upgrade_tests"]["detail"]
    assert "5-scos-next" in health["upgrade_tests"]["detail"]
    assert "browser page" in health["upgrade_tests"]["detail"]
    assert "Source health" not in html
    assert data["source_health"]  # still computed for quality; not shown on Summary
    row = next(item for item in data["line_status"] if item["version"] == "5.0")
    assert row["days_since_last"] == (date(2026, 11, 19) - date(2026, 11, 9)).days


def test_executive_acceptance_uses_previous_calendar_quarter():
    from report_data import previous_calendar_quarter, _compute_executive_last_quarter

    start, end, label = previous_calendar_quarter(date(2026, 11, 19))
    assert label == "Q3 2026"
    assert start == date(2026, 7, 1)
    assert end == date(2026, 9, 30)

    releases = [
        {
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 8, 10),
            "version": "4.22",
        },
        {
            "phase": "Rejected",
            "release_class": "rejected",
            "created_date": date(2026, 8, 20),
            "version": "4.22",
        },
        {
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 11, 1),  # outside last quarter
            "version": "5.0",
        },
    ]
    executive = _compute_executive_last_quarter(releases, date(2026, 11, 19))
    assert executive["window_label"] == "Q3 2026"
    assert executive["accepted_stable_count"] == 1
    assert executive["acceptance_rate"] == 50.0
    assert executive["coverage_incomplete"] is False


def test_fetch_start_covers_previous_quarter_for_ytd_jan():
    from report_data import fetch_start_covering_previous_quarter, previous_calendar_quarter

    # YTD in February: report starts Jan 1, previous quarter is Q4 prior year.
    report_start = date(2027, 1, 1)
    report_end = date(2027, 2, 15)
    pq_start, pq_end, label = previous_calendar_quarter(report_end)
    assert label == "Q4 2026"
    assert pq_start == date(2026, 10, 1)
    assert fetch_start_covering_previous_quarter(report_start, report_end) == pq_start
    # Mid-year YTD: fetch start stays at Jan 1 (already covers Q4? No — prev Q is Q1).
    # Q2 report end → previous is Q1, which is after Jan 1, so fetch stays Jan 1.
    assert fetch_start_covering_previous_quarter(
        date(2026, 1, 1), date(2026, 5, 1)
    ) == date(2026, 1, 1)


def test_executive_uses_prior_context_outside_ytd_window(tmp_path):
    """Q4 prior-year tags kept as prior_context still feed Summary when report is YTD."""
    from report_data import load_and_compute
    from build_html_report import build_html

    doc = {
        "schema_version": 2,
        "generated_at_utc": "2027-02-15T00:00:00Z",
        "report_start_utc": "2027-01-01",
        "report_end_utc": "2027-02-15",
        "fetch_start_utc": "2026-10-01",
        "streams": {
            "4-scos-stable": {
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "coverage": {"status": "ok"},
                "releases": [
                    _tag("4.22.0-okd-scos.20", "2026-10-10T00:00:00Z"),
                    _tag("4.22.0-okd-scos.21", "2026-11-05T00:00:00Z"),
                    _tag("4.22.0-okd-scos.22", "2026-12-12T00:00:00Z"),
                    _tag("4.22.0-okd-scos.23", "2027-01-20T00:00:00Z"),
                ],
            },
        },
    }
    path = tmp_path / "okd.json"
    path.write_text(json.dumps(doc))
    data = load_and_compute(str(path))
    assert data["date_range"]["start"] == "2027-01-01"
    # YTD metrics see only Jan+ tags.
    assert data["okd_summary"]["accepted"] == 1
    assert sum(data["okd_monthly"]["accepted_stable"]) == 1
    # Summary previous-quarter tile uses Q4 2026 prior_context (3 accepts).
    assert data["executive"]["window_label"] == "Q4 2026"
    assert data["executive"]["accepted_stable_count"] == 3
    assert data["executive"]["coverage_incomplete"] is False
    html = build_html(data)
    assert "Accepted stable releases (Q4 2026)" in html
    assert "Previous-quarter coverage incomplete" not in html


def test_executive_marks_incomplete_when_prior_quarter_missing(tmp_path):
    from report_data import load_and_compute
    from build_html_report import build_html

    doc = {
        "schema_version": 2,
        "generated_at_utc": "2027-02-15T00:00:00Z",
        "report_start_utc": "2027-01-01",
        "report_end_utc": "2027-02-15",
        "streams": {
            "4-scos-stable": {
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "coverage": {"status": "ok"},
                "releases": [
                    _tag("4.22.0-okd-scos.23", "2027-01-20T00:00:00Z"),
                ],
            },
        },
    }
    path = tmp_path / "okd.json"
    path.write_text(json.dumps(doc))
    data = load_and_compute(str(path))
    assert data["executive"]["window_label"] == "Q4 2026"
    assert data["executive"]["accepted_stable_count"] == 0
    assert data["executive"]["coverage_incomplete"] is True
    html = build_html(data)
    assert "Previous-quarter coverage incomplete" in html


def test_executive_incomplete_on_partial_quarter_overlap():
    """Report start mid-quarter without prefix tags under-counts even if tail tags exist."""
    from report_data import _compute_executive_last_quarter

    releases = [
        {
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 8, 20),
            "version": "4.22",
        },
        {
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 9, 10),
            "version": "4.22",
        },
    ]
    # Report starts 15 Aug; previous quarter is Q2… wait, report_end in Q3 → prev is Q2.
    # Use report_end in Q4 so previous is Q3; report_start mid-Q3.
    executive = _compute_executive_last_quarter(
        releases,
        date(2026, 10, 15),
        report_start=date(2026, 8, 15),
    )
    assert executive["window_label"] == "Q3 2026"
    assert executive["accepted_stable_count"] == 2
    assert executive["coverage_incomplete"] is True  # July 1–Aug 14 missing

    covered = _compute_executive_last_quarter(
        releases
        + [{
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 7, 8),
            "version": "4.22",
        }],
        date(2026, 10, 15),
        report_start=date(2026, 8, 15),
    )
    assert covered["coverage_incomplete"] is False
    assert covered["accepted_stable_count"] == 3

    # Explicit fetch_start on quarter start wins even with sparse tags.
    fetched = _compute_executive_last_quarter(
        releases,
        date(2026, 10, 15),
        report_start=date(2026, 8, 15),
        fetch_start=date(2026, 7, 1),
    )
    assert fetched["coverage_incomplete"] is False

    # Cadence stream fetch failure always flags incomplete (even mid-year YTD).
    failed = _compute_executive_last_quarter(
        [],
        date(2027, 2, 15),
        report_start=date(2027, 1, 1),
        fetch_start=date(2026, 10, 1),
        stream_fetch_failed=True,
    )
    assert failed["window_label"] == "Q4 2026"
    assert failed["coverage_incomplete"] is True
    midyear_failed = _compute_executive_last_quarter(
        [],
        date(2026, 11, 19),
        report_start=date(2026, 1, 1),
        fetch_start=date(2026, 1, 1),
        stream_fetch_failed=True,
    )
    assert midyear_failed["window_label"] == "Q3 2026"
    assert midyear_failed["coverage_incomplete"] is True


def test_q3_accepted_stable_includes_minor_and_matches_monthly():
    """Q3 accepted-stable Summary total includes minor new-line-start; equals monthly sum."""
    from report_data import (
        _compute_executive_last_quarter,
        _compute_monthly,
        is_accepted_stable,
    )

    # 4.22: 4 accepted stable; 5.0: 2 including one minor new-line-start → 6.
    releases = [
        {"phase": "Accepted", "release_class": "regular_stable", "created_date": date(2026, 7, 8), "version": "4.22", "name": "4.22.0-okd-scos.10"},
        {"phase": "Accepted", "release_class": "regular_stable", "created_date": date(2026, 7, 22), "version": "4.22", "name": "4.22.0-okd-scos.11"},
        {"phase": "Accepted", "release_class": "regular_stable", "created_date": date(2026, 8, 5), "version": "4.22", "name": "4.22.0-okd-scos.12"},
        {"phase": "Accepted", "release_class": "regular_stable", "created_date": date(2026, 8, 19), "version": "4.22", "name": "4.22.0-okd-scos.13"},
        {"phase": "Accepted", "release_class": "minor", "created_date": date(2026, 9, 2), "version": "5.0", "name": "5.0.0-okd-scos.0"},
        {"phase": "Accepted", "release_class": "regular_stable", "created_date": date(2026, 9, 16), "version": "5.0", "name": "5.0.0-okd-scos.1"},
        {"phase": "Rejected", "release_class": "rejected", "created_date": date(2026, 9, 20), "version": "5.0", "name": "5.0.0-okd-scos.2"},
        {"phase": "Accepted", "release_class": "hotfix", "created_date": date(2026, 9, 25), "version": "5.0", "name": "5.0.0-okd-scos.hotfix.1"},
    ]
    assert sum(1 for r in releases if is_accepted_stable(r)) == 6
    executive = _compute_executive_last_quarter(releases, date(2026, 11, 19))
    assert executive["window_label"] == "Q3 2026"
    assert executive["accepted_stable_count"] == 6
    by_line = {row["version"]: row["count"] for row in executive["accepted_stable_breakdown"]}
    assert by_line == {"4.22": 4, "5.0": 2}
    assert executive["accepted_stable_new_line_starts"] == 1

    monthly = _compute_monthly(releases)
    # Jul–Sep only in this synthetic set.
    assert sum(monthly["accepted_stable"]) == 6
    assert sum(monthly["rejected"]) == 1
    # Hotfix Accepted must not inflate accepted_stable.
    assert all(not is_accepted_stable(r) for r in releases if r["release_class"] == "hotfix")


def test_cadence_target_le_10_and_late_over_15_exclude_open_interval():
    from report_data import build_line_status, _compute_cadence_by_version, _attach_per_stream_cadence

    releases = [
        {
            "name": "5.0.0-okd-scos.0",
            "version": "5.0",
            "phase": "Accepted",
            "release_class": "minor",
            "created_date": date(2026, 7, 1),
            "created": "2026-07-01T00:00:00Z",
        },
        {
            "name": "5.0.0-okd-scos.1",
            "version": "5.0",
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 7, 11),  # 10 days — on target
            "created": "2026-07-11T00:00:00Z",
        },
        {
            "name": "5.0.0-okd-scos.2",
            "version": "5.0",
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 7, 26),  # 15 days — not late (>15 required)
            "created": "2026-07-26T00:00:00Z",
        },
        {
            "name": "5.0.0-okd-scos.3",
            "version": "5.0",
            "phase": "Accepted",
            "release_class": "regular_stable",
            "created_date": date(2026, 8, 11),  # 16 days — late
            "created": "2026-08-11T00:00:00Z",
        },
    ]
    _attach_per_stream_cadence(releases)
    cadence = _compute_cadence_by_version(releases)
    row = cadence["per_stream"][0]
    assert sorted(row["values"]) == [10, 15, 16]
    assert row["pct_le_10"] == round(1 / 3 * 100, 1)  # only 10 qualifies
    assert row["gaps_over_15"] == 1  # only 16

    lines = {r["version"]: r for r in build_line_status(releases, date(2026, 9, 1))}
    assert lines["5.0"]["n"] == 3
    assert lines["5.0"]["pct_le_10"] == round(1 / 3 * 100, 1)
    assert lines["5.0"]["gaps_over_15"] == 1
    assert lines["5.0"]["days_since_last"] == (date(2026, 9, 1) - date(2026, 8, 11)).days
    assert lines["5.0"]["days_since_last"] not in lines["5.0"]["gaps"]
    assert lines["5.0"]["max"] == 16


def test_merged_cadence_table_and_no_summary_release_lines(data_full):
    html = build_html(data_full)
    exec_html = html[html.find('id="executive"'):html.find('id="predictability"')]
    pred = html[html.find('id="predictability"'):html.find('id="streams"')]
    assert "Release-line cadence and status" in pred
    assert "Per-stream cadence" not in pred
    assert "<th>Release line</th>" in pred
    assert "Days since release" in pred
    assert "Release lines" not in exec_html
    assert "Kubernetes published" in html
    assert "SCOS build date" in html
    assert "Days to first stable OKD release" in html
    assert "Installer boot-image cadence" in html
    assert "does not establish the cause" in html


def test_stale_telemetry_warns_but_report_builds(tmp_path, monkeypatch, capsys):
    from report_data import TELEMETRY_STALE_DAYS, telemetry_is_stale, load_and_compute
    from build_html_report import build_html

    assert telemetry_is_stale("2020-01-01") is True
    assert telemetry_is_stale(date.today().isoformat()) is False
    # Missing / unparseable snapshot is treated as stale (aligned with workflow warning).
    assert telemetry_is_stale(None) is True
    assert telemetry_is_stale("") is True
    assert telemetry_is_stale("not-a-date") is True

    fixture = Path(__file__).resolve().parent / "fixtures"
    data = load_and_compute(
        str(fixture / "okd_releases.json"),
        str(fixture / "telemetry.json"),
        str(fixture / "github_health.json"),
    )
    tel = data["telemetry"]
    assert tel is not None
    # Fixture snapshot is old relative to "today" in 2026+ CI/local.
    if tel.get("snapshot_at"):
        # Force stale for HTML path.
        tel["snapshot_stale"] = True
        tel["snapshot_age_days"] = TELEMETRY_STALE_DAYS + 5
        tel["snapshot_at"] = "2026-01-01"
    html = build_html(data)
    assert "Telemetry snapshot is stale" in html
    assert "OKD Insights" in html  # report still generated


def test_missing_snapshot_at_marks_telemetry_stale(tmp_path):
    from report_data import load_and_compute
    from build_html_report import build_html

    fixture = Path(__file__).resolve().parent / "fixtures"
    tel_doc = json.loads((fixture / "telemetry.json").read_text())
    tel_doc.pop("snapshot_at", None)
    tel_path = tmp_path / "telemetry.json"
    tel_path.write_text(json.dumps(tel_doc))
    data = load_and_compute(
        str(fixture / "okd_releases.json"),
        str(tel_path),
        str(fixture / "github_health.json"),
    )
    assert data["telemetry"]["snapshot_stale"] is True
    assert data["telemetry"]["snapshot_age_days"] is None
    html = build_html(data)
    assert "Telemetry snapshot is stale" in html
    assert "missing or unparseable" in html


def test_quiet_streams_are_omitted_from_streams_tables(tmp_path):
    doc = {
        "schema_version": 2,
        "generated_at_utc": "2026-11-18T00:00:00Z",
        "report_start_utc": "2026-10-20",
        "report_end_utc": "2026-11-19",
        "streams": {
            "5-scos-stable": {
                "role": "stable",
                "feeds_cadence": True,
                "feeds_counts": True,
                "coverage": {"status": "ok", "tags_seen": 8, "tags_in_window": 1},
                "releases": [_tag("5.0.0-okd-scos.6", "2026-11-09T00:00:00Z")],
            },
            "4.15.0-0.okd-scos": {
                "role": "ci",
                "feeds_cadence": False,
                "feeds_counts": False,
                "coverage": {"status": "ok", "tags_seen": 5, "tags_in_window": 0},
                "releases": [],
            },
            "4-scos-nightly": {
                "role": "nightly",
                "feeds_cadence": False,
                "feeds_counts": False,
                "coverage": {"status": "unavailable", "error": "stream not found", "tags_seen": 0},
                "releases": [],
            },
        },
    }
    path = tmp_path / "okd_releases.json"
    path.write_text(json.dumps(doc))
    html = build_html(load_and_compute(str(path)))
    active_at = html.index("<h2>Acceptance by stream")
    active = html[active_at:]
    assert "Quiet streams" not in html
    assert "5-scos-stable" in active
    assert "4-scos-nightly" in active
    assert "4.15.0-0.okd-scos" not in active


def test_trend_point_dates_are_eleven_month_ends_plus_snapshot():
    from fetch_telemetry import trend_point_dates

    points = trend_point_dates(date(2026, 11, 19))
    assert len(points) == 12
    assert points[-1] == date(2026, 11, 19)
    assert points[0] == date(2025, 12, 31)
    assert points[10] == date(2026, 10, 31)
    # No point uses a future day relative to the snapshot.
    assert all(p <= date(2026, 11, 19) for p in points)


def test_build_trend_points_classifies_older_newer_and_change():
    from fetch_telemetry import build_trend_points, summarize_management_answers, detect_operator_spikes

    point_dates = [date(2026, 1, 31), date(2026, 2, 28)]
    versions_by_date = {
        "2026-01-31": [{"version": "4.22", "cluster_count": 80}, {"version": "5.0", "cluster_count": 0}],
        "2026-02-28": [{"version": "4.22", "cluster_count": 60}, {"version": "5.0", "cluster_count": 30}],
    }
    points = build_trend_points(point_dates, versions_by_date)
    assert points[0]["cluster_change_from_previous"] is None
    assert points[0]["older_share"] == 100.0
    assert points[0]["newer_share"] == 0.0
    assert points[1]["active_reporting_clusters"] == 90
    assert points[1]["cluster_change_from_previous"] == 10
    assert points[1]["older_share"] == pytest.approx(66.7, abs=0.1)
    assert points[1]["newer_share"] == pytest.approx(33.3, abs=0.1)

    operators_by_date = {
        "2026-01-31": [{"name": "rising-op", "count": 2}],
        "2026-02-28": [{"name": "rising-op", "count": 20}],
    }
    active = {p["date"]: p["active_reporting_clusters"] for p in points}
    spikes = detect_operator_spikes(operators_by_date, active, point_dates)
    assert [s["name"] for s in spikes] == ["rising-op"]
    answers = summarize_management_answers(points, spikes)
    assert answers["population"]["status"] == "increasing"
    assert answers["older_vs_newer"]["status"] == "shifting_to_newer"
    assert answers["operator_spikes"]["status"] == "spikes_detected"
    assert answers["adoption_5x"]["before_active_reporting_clusters"] == 80


def test_telemetry_trends_section_visible_when_payload_missing(data_full):
    data_full["telemetry"]["trends"] = None
    html = build_html(data_full)
    tel = html[html.find('id="telemetry"'):html.find('id="dictionary"')]
    assert "Telemetry trends — last 12 months" in tel
    assert "No trends payload" in tel
    assert "Current snapshot" in tel
    assert "Version snapshot" in tel


def test_telemetry_trends_render_from_answers_payload(data_full):
    trends = data_full["telemetry"]["trends"]
    assert len(trends["points"]) == 12
    assert trends["points"][-1]["date"] == data_full["telemetry"]["snapshot_at"]
    answers = trends["answers"]
    html = build_html(data_full)
    assert "Telemetry trends — last 12 months" in html
    assert "How is it changing?" in html
    assert "Last 12 monthly snapshots (through Jun 30, 2026)." in html
    assert "Active = reported a valid OKD version in the prior 28 days." in html
    assert "Twelve UTC reporting points" not in html
    # Answer cards use precomputed answers fields (first → latest).
    assert f'{answers["population"]["start"]} → {answers["population"]["end"]}' in html
    assert "100.0% → 50.7%" in html  # older share from answers
    assert "0.0% → 49.3%" in html  # newer share from answers
    assert ">1<" in html or answers["operator_spikes"]["count"] == 1
    assert "community-sample-operator" in html
    assert "Prior baseline" in html
    assert "Current count / share" in html
    assert "Spike date" not in html
    assert "Monthly change" in html
    assert "Jul 2025" in html
    assert "Jun 2026" in html
    assert "Current snapshot" in html
    assert "Version snapshot" in html
    # Trends section comes before the snapshot heading.
    assert html.find("Telemetry trends — last 12 months") < html.find("Current snapshot")
    assert html.find("Current snapshot") < html.find("Version snapshot")


def test_top_versions_with_others_keeps_four_plus_others():
    from build_html_report import _top_versions_with_others

    versions = [
        ("5.0", 40),
        ("4.22", 30),
        ("4.21", 20),
        ("4.20", 10),
        ("4.19", 5),
        ("4.18", 3),
    ]
    rows = _top_versions_with_others(versions, denom=108, limit=4)
    assert [name for name, _, _ in rows] == ["5.0", "4.22", "4.21", "4.20", "Others"]
    assert rows[-1][1] == 8
    assert rows[-1][2] == round(8 / 108 * 100, 1)


def _lead_block(rows):
    measured = [r["days_to_stable"] for r in rows if r.get("days_to_stable") is not None]
    return {
        "metric_id": "rebase_to_stable_hours",
        "status": "ok" if measured else "unavailable",
        "reason": None if measured else "No measured deliveries.",
        "rows": rows,
        "percentiles": {
            "n": len(measured),
            "p50": measured[len(measured) // 2] if measured else None,
        } if measured else {},
    }


def test_latest_lead_row_uses_newest_stable_date():
    block = _lead_block([
        {
            "kubernetes_version": "v1.1.0",
            "first_stable_date": "2026-01-01",
            "days_to_stable": 40,
            "rebase_ready_at_utc": "2025-11-22",
            "first_stable": "old",
        },
        {
            "kubernetes_version": "v1.2.0",
            "first_stable_date": "2026-11-19",
            "days_to_stable": 22,
            "rebase_ready_at_utc": "2026-10-28",
            "first_stable": "new",
        },
        {
            "kubernetes_version": "v1.1.5",
            "first_stable_date": "2026-06-01",
            "days_to_stable": 10,
            "rebase_ready_at_utc": "2026-05-22",
            "first_stable": "mid",
        },
    ])
    latest = latest_lead_row(block)
    assert latest["kubernetes_version"] == "v1.2.0"
    assert latest["days_to_stable"] == 22
    recent = recent_lead_rows(block, limit=2)
    assert [r["kubernetes_version"] for r in recent] == ["v1.2.0", "v1.1.5"]
    assert len(recent_lead_rows(block, limit=RECENT_DELIVERY_LIMIT)) == 3


def test_component_delivery_tab_layout(data_full):
    html = build_html(data_full)
    assert ">Component Delivery<" in html or "Component Delivery</button>" in html
    assert "Kubernetes historical median" not in html
    assert "Longest recent waits" not in html
    assert "Recent Kubernetes deliveries" not in html
    assert "Ready date from" not in html
    assert "two separate clocks" in html
    assert "View all Kubernetes delivery records" in html
    assert "View all SCOS delivery records" in html
    assert "Installer boot images" in html
    assert "Installer boot image history has not been fetched." in html
    assert 'href="#def-rebase_to_stable_hours"' in html
    assert 'href="#def-scos_to_stable_hours"' in html
    assert 'href="#def-boot_image_update"' in html
    assert 'href="#def-rebase_ready_at"' in html
    assert 'href="#def-scos_ready_at"' in html
    assert f"Recent deliveries (last {RECENT_DELIVERY_LIMIT} each)" in html
    assert "How this is measured" in html
    assert "Recent deliveries (last" in html


def test_component_delivery_unavailable_states_do_not_crash():
    data = {
        "rebase_lead": {
            "status": "unavailable",
            "reason": "No Kubernetes publish times.",
            "rows": [],
            "percentiles": {},
        },
        "scos_lead": {
            "status": "unavailable",
            "reason": "No SCOS dates.",
            "rows": [],
            "percentiles": {},
        },
        "boot_images": {
            "status": "unavailable",
            "reason": "Boot images were not fetched.",
            "rows": [],
        },
    }
    html = render_lead_times(data)
    assert "n/a" in html
    assert "No Kubernetes publish times." in html
    assert "Boot images were not fetched." in html
    assert "View all Kubernetes delivery records" in html
    assert "Installer image details" not in html

    with_boot = dict(data)
    with_boot["boot_images"] = {
        "status": "ok",
        "reason": None,
        "reading": "Sample reading.",
        "rows": [{
            "id": "scos",
            "label": "CentOS Stream CoreOS",
            "path": "data/data/coreos/scos.json",
            "build": "10.0.20261110-0",
            "last_update": "2026-10-16",
            "days_since": 49,
            "gap_days": 337,
            "updates_in_window": 1,
        }],
    }
    boot_html = render_lead_times(with_boot)
    assert "Installer image details" in boot_html
    assert "CentOS Stream CoreOS" in boot_html
    assert "10.0.20261110-0" in boot_html


def test_github_backlog_words():
    assert _backlog_words(12) == "grew by 12"
    assert _backlog_words(-3) == "shrank by 3"
    assert _backlog_words(0) == "unchanged"
    assert _backlog_words(None) == "—"


def test_summary_tab_and_scope_note(data_full):
    html = build_html(data_full)
    assert ">Summary<" in html
    assert ">Executive<" not in html
    assert "Inventory" not in html
    assert "Stable stream inventory" not in html
    assert "Time scopes in this report" in html
    assert 'class="delivery-details" open>' not in html
    assert "Generated " in html and "UTC" in html
    assert "Sources: release controller, GitHub, Snowflake" not in html
    assert "Summary accepted-stable and acceptance tiles" in html
    assert "Summary days-since-last-5.0 uses the report end" in html
    assert "Summary GitHub tiles and the Issues tab use the GitHub fetch" in html
    assert "Kubernetes publication" in html
    assert "Dates display in UTC" in html
    assert "percentiles use nearest-rank" in html
    assert "Component Delivery" in html
    assert 'data-tab="issues"' in html
    assert ">Issues<" in html
    assert 'href="#def-github_open_issues"' in html
    exec_html = html[html.find('id="executive"'):html.find('id="predictability"')]
    assert "Release lines" not in exec_html
    assert "Finished waits" not in exec_html
    assert "<th>Days since last</th>" not in exec_html
    assert exec_html.count("<th>Note</th>") == 0
    assert "Days since last 5.0 accepted" in exec_html
    assert "Cadence is shown separately by release line" in exec_html
    assert "Lead-time status" not in html
    assert "unique_paths_observed" not in html
    assert "Average time to close" in html
    assert "Needs triage / unlabeled" in html
    assert "Matched by current rules" not in html
    assert "Matching rules only" not in html
    assert "No blockers found by current rules" not in html
    assert "<th>Matched by</th>" not in html
    assert "Open blockers" not in html
    assert 'data-tab="blockers"' not in html
    assert ">Blockers<" not in html
    assert "Linked Jira" in html
    assert "No release-critical blockers." not in html
    assert "Release-critical blockers (GitHub as of" in html
    assert "Accepted stable releases (" in html
    assert "Stable tag acceptance (" in html
    assert "Days since last 5.0 accepted (as of" in html
    assert "Open GitHub issues (as of" in html


def test_exception_gap_start_alone_does_not_mark_finished_gaps():
    from report_data import _compute_predictability

    releases = [
        {
            "name": "4.22.0-okd-scos.10",
            "version": "4.22",
            "created": "2026-09-09T00:00:00Z",
            "stream_cadence_days": 8,
        },
        {
            "name": "4.22.0-okd-scos.8",
            "version": "4.22",
            "created": "2026-08-20T00:00:00Z",
            "stream_cadence_days": 38,
        },
    ]
    # gap_start alone is a line-stop marker; Predictability Note needs gap_end.
    line_stop = [{"stream_version": "4.22", "gap_start": "2026-09-09", "reason": "stable updates moved to 5.0"}]
    pred = _compute_predictability(releases, line_stop)
    assert all(g.get("delay_reason") is None for g in pred["all_gaps"])

    with_end = [{
        "stream_version": "4.22",
        "gap_start": "2026-08-01",
        "gap_end": "2026-08-20",
        "reason": "recorded long wait",
        "source_url": "https://example.test",
    }]
    pred = _compute_predictability(releases, with_end)
    by_name = {g["release"]: g for g in pred["all_gaps"]}
    assert by_name["4.22.0-okd-scos.8"]["delay_reason"] == "recorded long wait"
    assert by_name["4.22.0-okd-scos.10"]["delay_reason"] is None


def test_finished_gaps_table_has_no_note_column(data_full):
    from build_html_report import render_predictability

    html = render_predictability(data_full)
    assert "Release-line cadence and status" in html
    assert "All completed release-to-release intervals" in html
    assert "<th>Note</th>" not in html
    assert "Explained" not in html
    assert "showTab('blockers')" not in html
    assert "Completed release-to-release intervals" in html
    assert "Typical interval (P50 / median)" in html
    assert "% ≤10 days" in html or "% &le;10 days" in html or "% ≤10 days" in html


def test_github_issue_health_layout(data_full):
    html = render_github_insights(data_full)
    assert "GitHub issue health" in html
    assert ">Opened<" in html or "Opened" in html
    assert "Closed" in html
    assert "Backlog change" in html
    assert "Still open from quarter" in html
    assert "Quality signals" in html
    assert "Average time to close" in html
    assert "Needs triage / unlabeled" in html
    assert "Linked Jira" in html
    assert "Unverified Jira text" in html
    assert ">Needs triage<" not in html
    assert "Avg days to close" not in html
    assert "Unlabeled / needs-info" not in html
    assert "Backlog (opened − closed)" not in html
    assert "This quarter." not in html
    assert "remain open." not in html
    assert 'href="#def-github_quarter_volume"' in html
    assert 'href="#def-github_net_backlog_change"' in html
    assert 'href="#def-github_still_open_from_quarter"' in html
    assert 'href="#def-github_avg_resolve_days"' in html
    assert 'href="#def-github_unlabeled_needs_info_share"' in html
    # Volume metrics must not reappear as quality-signal rows.
    quality_at = html.index("Quality signals")
    quality = html[quality_at:]
    assert "Opened" not in quality
    assert "Closed" not in quality
    assert "Backlog change" not in quality
    assert "Still open" not in quality


def test_github_issue_health_unavailable_and_missing_previous():
    assert "GitHub insights unavailable" in render_github_insights({})
    html = render_github_insights({
        "github": {
            "insights": {
                "quarter": {
                    "this_quarter": {
                        "label": "Q4 2026",
                        "partial": True,
                        "end": "2026-11-19",
                        "opened": 18,
                        "closed": 6,
                        "net_backlog_change": 12,
                        "still_open_from_period": 15,
                        "avg_resolve_days": 19.3,
                        "unlabeled_needs_info_share": 27.8,
                    },
                    "previous_quarter": {},
                }
            }
        }
    })
    assert "GitHub issue health" in html
    assert "through Nov 19, 2026" in html
    assert "Previous quarter: —" in html
    assert "grew by 12" in html
    assert "This quarter." not in html
    assert "remain open." not in html
