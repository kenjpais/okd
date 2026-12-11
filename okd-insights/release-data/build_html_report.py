#!/usr/bin/env python3
"""Assemble the OKD insights HTML report."""

from __future__ import annotations

import argparse
import base64
import html as html_lib
import os
import sys
from datetime import date

from report_data import load_and_compute

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_charts_dir = os.path.join(os.path.dirname(SCRIPT_DIR), "public", "charts")


def esc(value) -> str:
    return html_lib.escape("" if value is None else str(value))


def img_tag(filename, alt=""):
    path = os.path.join(_charts_dir, filename)
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    return (
        f'<img src="data:image/png;base64,{b64}" alt="{esc(alt)}" '
        f'style="max-width:100%;height:auto;border-radius:6px;margin:8px 0">'
    )


def callout(style, title, body):
    return f'<div class="callout callout-{style}"><b>{esc(title)}</b><p>{esc(body)}</p></div>'


def pill(text, style="g"):
    return f'<span class="pill pill-{style}">{esc(text)}</span>'


def _link_label(reason: str) -> str:
    return {
        "verified_remotelink": "Jira links back to this GitHub issue",
        "verified_public_issue": "Public Jira issue",
        "verified_approval": "Reviewed approval",
        "text_only": "Mentioned in text only",
        "not_found": "Jira issue was not found",
        "verification_unavailable": "Jira could not be read",
    }.get(reason or "", reason or "")


def def_link(metric_id: str) -> str:
    if not metric_id:
        return ""
    return (
        f' <a class="def-link" href="#def-{esc(metric_id)}" '
        f'title="Open this definition">defn</a>'
    )


def unavailable(reason: str) -> str:
    return callout("n", "Not available yet.", reason)


def stat_tile(value, label, color="", metric_id="", sentence=False):
    classes = "stat-value" + (" sentence" if sentence else "") + (f" {color}" if color else "")
    label_class = "stat-label plain" if sentence else "stat-label"
    return (
        f'<div class="stat"><div class="{classes}">{esc(value)}</div>'
        f'<div class="{label_class}">{esc(label)}{def_link(metric_id)}</div></div>'
    )


def fmt_date(iso: str) -> str:
    try:
        return date.fromisoformat(iso[:10]).strftime("%b %-d, %Y")
    except (ValueError, TypeError):
        return iso or ""


def fmt_month(iso: str) -> str:
    try:
        return date.fromisoformat(iso[:10]).strftime("%b %Y")
    except (ValueError, TypeError):
        return iso or ""


def _fmt_share(value) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return str(value)


def _fmt_change(value) -> str:
    if value is None:
        return "—"
    try:
        n = int(value)
    except (TypeError, ValueError):
        return str(value)
    if n > 0:
        return f"+{n}"
    return str(n)


def meter(parts: list[tuple[str, float]]) -> str:
    """Horizontal stacked bar. parts are (css class, percent of the row)."""
    spans = "".join(
        f'<span class="{cls}" style="width:{width:.1f}%"></span>'
        for cls, width in parts
        if width > 0
    )
    if not spans:
        return ""
    return f'<div class="meter" aria-hidden="true">{spans}</div>'


def share_meter(accepted: int, rejected: int, other: int) -> str:
    total = accepted + rejected + other
    if total <= 0:
        return ""
    return meter([
        ("meter-ok", 100.0 * accepted / total),
        ("meter-bad", 100.0 * rejected / total),
        ("meter-other", 100.0 * other / total),
    ])


def scale_meter(value: float, scale: float, kind: str) -> str:
    if scale <= 0:
        return ""
    width = min(100.0, 100.0 * float(value) / scale)
    return meter([(kind, width)])


def render_css():
    return """<style>
  * { margin:0; padding:0; box-sizing:border-box; }
  body { font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; color:#1a1a2e; line-height:1.6; background:#fff; }
  .container { max-width:960px; margin:0 auto; padding:32px 24px; }
  h1 { font-size:22px; font-weight:700; margin-bottom:2px; color:#1a1a2e; }
  h2 { font-size:16px; font-weight:700; margin:24px 0 10px; color:#2c5aa0; border-bottom:2px solid #e8ecf0; padding-bottom:4px; }
  h3 { font-size:13px; font-weight:600; margin:14px 0 6px; }
  .subtitle { color:#666; font-size:12px; margin-bottom:20px; }
  a { color:#2c5aa0; }
  .def-link { font-size:9px; font-weight:700; text-transform:uppercase; margin-left:4px; text-decoration:none; border:1px solid #2c5aa0; border-radius:3px; padding:0 4px; }
  .def-link:hover { background:#ddf4ff; }
  .def-current { background:#ddf4ff; border-radius:4px; box-shadow:0 0 0 2px #2c5aa0; }
  .tabs { display:flex; gap:6px; margin-bottom:20px; flex-wrap:wrap; border-bottom:2px solid #e8ecf0; padding-bottom:8px; }
  .tab { padding:6px 14px; border-radius:6px 6px 0 0; border:1px solid #d0d7de; border-bottom:none; background:#f6f8fa; color:#57606a; cursor:pointer; font-size:12px; font-family:inherit; font-weight:500; }
  .tab:hover { background:#eef1f5; }
  .tab.active { background:#fff; color:#2c5aa0; font-weight:700; border-bottom:2px solid #fff; margin-bottom:-2px; }
  .stats { display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin:16px 0; }
  .stat { text-align:center; padding:14px 8px; border:1px solid #d0d7de; border-radius:8px; background:#f6f8fa; }
  .stat-value { font-size:26px; font-weight:700; }
  .stat-value.sentence { font-size:13px; line-height:1.35; letter-spacing:0; }
  .stat-label { font-size:10px; color:#57606a; text-transform:uppercase; letter-spacing:0.5px; margin-top:2px; }
  .stat-label.plain { text-transform:none; letter-spacing:0; font-size:11px; }
  .stat-prev { font-size:11px; color:#57606a; margin-top:6px; }
  .github-health-sub { font-size:13px; color:#444; margin:4px 0 14px; font-weight:600; }
  .green { color:#1a7f37; } .blue { color:#2c5aa0; } .orange { color:#bf6a20; }
  table { width:100%; border-collapse:collapse; font-size:12px; margin:10px 0 16px; }
  th { background:#f6f8fa; color:#57606a; font-weight:600; font-size:10px; text-transform:uppercase; letter-spacing:0.4px; padding:8px 10px; text-align:left; border:1px solid #d0d7de; }
  td { padding:6px 10px; border:1px solid #d0d7de; vertical-align:top; }
  td.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
  .meter { display:flex; height:8px; min-width:72px; max-width:160px; background:#eef1f4; border-radius:4px; overflow:hidden; margin-top:4px; }
  .meter span { display:block; height:100%; }
  .meter-ok { background:#1a7f37; } .meter-bad { background:#cf222e; } .meter-info { background:#2c5aa0; } .meter-other { background:#afb8c1; }
  tr:nth-child(even) td { background:#fafbfc; }
  tr.danger td { background:#ffebe9; }
  .callout { padding:10px 14px; margin:8px 0; border-left:3px solid; border-radius:4px; font-size:12px; }
  .callout-i { border-color:#2c5aa0; background:#ddf4ff; }
  .callout-w { border-color:#bf6a20; background:#fff8c5; }
  .callout-n { border-color:#656d76; background:#f6f8fa; }
  .callout b { font-size:12px; } .callout p { color:#444; margin-top:3px; font-size:11px; }
  .pill { display:inline-block; padding:1px 8px; border-radius:10px; font-size:10px; font-weight:600; }
  .pill-b { background:#ddf4ff; color:#2c5aa0; }
  .divider { border:none; border-top:1px solid #e8ecf0; margin:20px 0; }
  .section { display:none; } .section.active { display:block; }
  .footer { margin-top:28px; font-size:11px; color:#666; border-top:1px solid #e8ecf0; padding-top:12px; }
  .delivery-intro { font-size:13px; color:#444; margin:8px 0 12px; }
  .delivery-details { margin:8px 0 16px; font-size:12px; }
  .delivery-details summary { cursor:pointer; color:#2c5aa0; font-weight:600; }
  .delivery-details[open] summary { margin-bottom:8px; }
  .boot-cards { display:grid; grid-template-columns:repeat(3,1fr); gap:12px; margin:12px 0; }
  .boot-card { border:1px solid #d0d7de; border-radius:8px; background:#f6f8fa; padding:12px; }
  .boot-card h3 { margin:0 0 6px; font-size:13px; color:#1a1a2e; border:none; }
  .boot-card .boot-meta { font-size:12px; color:#444; }
  .boot-card .boot-meta div { margin:2px 0; }
  .boot-card .boot-build { font-size:11px; color:#57606a; margin-top:8px; word-break:break-all; }
  @media print { .tabs { display:none; } .section { display:block !important; page-break-inside:avoid; } .section + .section { page-break-before:always; } }
  @media (max-width:700px) { .stats { grid-template-columns:repeat(2,1fr); } .boot-cards { grid-template-columns:1fr; } }
</style>"""


def render_scope_note(data) -> str:
    """One visible note for the different cutoffs used across tabs."""
    dr = data.get("date_range") or {}
    exec_sum = data.get("executive") or {}
    gh_q = ((data.get("github") or {}).get("insights") or {}).get("quarter") or {}
    this_q = gh_q.get("this_quarter") or {}
    tel = data.get("telemetry") or {}

    report_label = dr.get("long_label") or dr.get("label") or "this report"
    accept_label = exec_sum.get("window_label") or "previous calendar quarter"
    gh_label = this_q.get("label") or "current calendar quarter"
    if this_q.get("partial") and this_q.get("end"):
        gh_span = f"{gh_label} through {fmt_date(this_q['end'])}"
    else:
        gh_span = gh_label

    tel_bits = []
    if tel and tel.get("status") != "unavailable":
        snap = tel.get("snapshot_at") or ""
        if snap:
            tel_bits.append(f"snapshot {fmt_date(snap)}")
        days = tel.get("activity_window_days")
        if days:
            tel_bits.append(f"{days}-day active window")
    tel_span = ", ".join(tel_bits) if tel_bits else "latest successful Snowflake snapshot when available"

    lag_bits = []
    report_end = dr.get("end")
    gh_end = this_q.get("end") or (data.get("github") or {}).get("report_end_utc")
    if report_end and gh_end:
        try:
            lag = (date.fromisoformat(str(report_end)[:10]) - date.fromisoformat(str(gh_end)[:10])).days
            if lag > 0:
                lag_bits.append(f"Issues data ends {lag} day{'s' if lag != 1 else ''} before the report end.")
        except ValueError:
            pass

    body = (
        f"Report window: {report_label} (UTC). "
        f"Summary accepted-stable and acceptance tiles use the previous calendar quarter ({accept_label}). "
        f"Summary days-since-last-5.0 uses the report end. "
        f"Summary GitHub tiles and the Issues tab use the GitHub fetch ({gh_span}). "
        f"Telemetry uses {tel_span}. "
        "Streams and Predictability cadence use the full report window (year to date when built with --preset ytd). "
        "Component Delivery measures Kubernetes publication (or SCOS build date) to first accepted stable OKD release "
        "(historical), not merge time or customer rollout. "
        "Telemetry trends are 12 monthly snapshots ending on the telemetry snapshot date."
    )
    if lag_bits:
        body += " " + " ".join(lag_bits)
    return (
        '<details class="delivery-details">'
        "<summary>Time scopes in this report</summary>"
        f"<p>{esc(body)}</p></details>\n"
    )


def render_executive(data):
    exec_sum = data.get("executive") or {}
    rate = exec_sum.get("acceptance_rate")
    accepted = exec_sum.get("accepted_stable_count", data.get("accepted_stable_count"))
    window_label = exec_sum.get("window_label") or "previous calendar quarter"
    gh = data.get("github") or {}
    blockers = (gh.get("blockers") or {}) if gh else {}
    report_end = (data.get("date_range") or {}).get("end") or ""
    as_of_report = fmt_date(report_end) if report_end else "report end"
    this_q = ((gh.get("insights") or {}).get("quarter") or {}).get("this_quarter") or {}
    gh_as_of = fmt_date(this_q.get("end") or "") if this_q.get("end") else "latest GitHub fetch"

    html = '<div id="executive" class="section active">\n'
    days_since_50 = None
    for row in data.get("line_status") or []:
        if str(row.get("version")) == "5.0" and row.get("status") != "replaced":
            days_since_50 = row.get("days_since_last")
            break
    since_50_color = ""
    if isinstance(days_since_50, int) and days_since_50 > 10:
        since_50_color = "orange"

    html += '<div class="stats">\n'
    html += stat_tile(
        accepted,
        f"Accepted stable releases ({window_label})",
        "green",
        "accepted_stable_release",
    )
    html += stat_tile(
        f"{rate}%" if rate is not None else "n/a",
        f"Stable tag acceptance ({window_label})",
        "blue",
        "acceptance_rate",
    )
    html += stat_tile(
        days_since_50 if days_since_50 is not None else "n/a",
        f"Days since last 5.0 accepted (as of {as_of_report})",
        since_50_color,
        "days_since_last_accepted",
    )
    open_b = blockers.get("open_count") if gh else None
    html += stat_tile(
        open_b if open_b is not None else "n/a",
        f"Release-critical blockers (GitHub as of {gh_as_of})",
        "orange",
        "release_critical_issue",
    )
    open_issues = ((gh.get("insights") or {}).get("open_now")) if gh else None
    html += stat_tile(
        open_issues if open_issues is not None else "n/a",
        f"Open GitHub issues (as of {gh_as_of})",
        "orange",
        "github_open_issues",
    )
    html += '</div>\n'

    if exec_sum.get("coverage_incomplete"):
        html += callout(
            "w",
            f"Previous-quarter coverage incomplete ({window_label}).",
            f"Release fetch did not fully cover {window_label}, so accepted-stable and "
            "acceptance tiles may under-count. Re-run with a fetch start at or before "
            f"{esc(exec_sum.get('window_start') or 'the quarter start')}.",
        )

    breakdown = exec_sum.get("accepted_stable_breakdown") or []
    new_line = exec_sum.get("accepted_stable_new_line_starts") or 0
    if breakdown:
        parts = [f'{row["version"]}: {row["count"]}' for row in breakdown]
        detail = "; ".join(parts)
        if new_line:
            detail += f". Includes {new_line} new-line-start release{'s' if new_line != 1 else ''}."
        html += callout(
            "i",
            f"Accepted stable releases ({window_label}) by release line.",
            detail,
        )

    html += callout(
        "i",
        "Summary scope.",
        f"{window_label} volume counts accepted stable releases across all lines. "
        "Cadence is shown separately by release line, year to date.",
    )

    html += (
        '<h2>Release counts by class (full report window)'
        + def_link("release_counts_by_class") + '</h2>\n'
    )
    count_rows = data["release_counts"]["rows"]
    html += '<table>\n<tr><th>Class</th><th>Count</th></tr>\n'
    for row in count_rows:
        html += (
            f'<tr><td>{esc(row["class"])}</td><td class="num">{esc(row["count"])}</td></tr>\n'
        )
    html += '</table>\n'
    html += img_tag(
        "01_monthly_volume.png",
        "OKD monthly stable release volume — accepted stable releases and rejected tags by month",
    )

    html += (
        '<p class="subtitle">Kubernetes publication to first stable OKD release: '
        '<a href="#leadtimes" onclick="showTab(\'leadtimes\')">Component Delivery</a>.</p>\n'
    )
    html += '</div>\n'
    return html


def render_predictability(data):
    pred = data["predictability"]
    lines = data.get("line_status") or []
    html = '<div id="predictability" class="section">\n'
    html += '<h2>Release-line cadence and status' + def_link("release_gap_days") + '</h2>\n'
    html += callout(
        "i",
        "Completed release-to-release intervals.",
        "Each completed interval is the calendar time between consecutive accepted releases "
        "on the same release line. Days since release is the current open interval and is not "
        "included in P50, average, P75, P90, % ≤10 days, >15 days, or longest interval. "
        "All cadence values are year to date for the report window, per release line.",
    )
    if not lines:
        html += unavailable("No release-line cadence data in this window.")
    else:
        html += (
            "<table>\n<tr>"
            "<th>Release line</th><th>Status</th>"
            "<th>Completed release-to-release intervals</th>"
            "<th>Typical interval (P50 / median)</th>"
            "<th>Average</th><th>P75</th><th>P90</th>"
            "<th>% ≤10 days</th><th>&gt;15 days</th>"
            "<th>Longest interval</th>"
            "<th>Most recent release</th><th>Days since release</th>"
            "</tr>\n"
        )
        for row in lines:
            retired = row.get("status") == "replaced"
            if retired:
                status = pill("Retired", "b")
            else:
                status = esc(
                    "Active" if row.get("status") == "active" else (row.get("status") or "Active")
                )
            n = row.get("n") or 0
            p50 = row.get("p50") if n else "n/a"
            mean = row.get("mean") if n else "n/a"
            p75 = row.get("p75") if n else "n/a"
            p90 = row.get("p90") if n else "n/a"
            pct = row.get("pct_le_10") if n else "n/a"
            over = row.get("gaps_over_15") if n else "n/a"
            longest = row.get("max") if n else "n/a"
            days_since = row.get("days_since_last")
            days_cell = days_since if days_since is not None else "—"
            html += (
                f'<tr><td>{esc(row.get("version"))}</td><td>{status}</td>'
                f'<td class="num">{esc(n)}</td>'
                f'<td class="num">{esc(p50)}</td><td class="num">{esc(mean)}</td>'
                f'<td class="num">{esc(p75)}</td><td class="num">{esc(p90)}</td>'
                f'<td class="num">{esc(pct)}</td><td class="num">{esc(over)}</td>'
                f'<td class="num">{esc(longest)}</td>'
                f'<td>{esc(row.get("last_release") or "—")}</td>'
                f'<td class="num">{esc(days_cell)}</td></tr>\n'
            )
        html += '</table>\n'
        html += img_tag(
            "03_cadence.png",
            "Completed release-to-release intervals by release line with target ≤10 days and late >15 days thresholds",
        )

    html += '<h2>All completed release-to-release intervals' + def_link("release_gap_days") + '</h2>\n'
    html += callout(
        "i",
        "How to read the bar.",
        "The bar fills at 15 days. Intervals of 10 days or fewer meet the target. "
        "Intervals longer than 15 days are late.",
    )
    html += (
        '<table>\n<tr><th>Release line</th><th>Release</th>'
        '<th>Interval (d)</th><th></th><th>Date</th></tr>\n'
    )
    for g in pred.get("all_gaps") or []:
        gap = g.get("gap_days") or 0
        cls = ' class="danger"' if g.get("over_15") else ""
        if isinstance(gap, (int, float)) and gap > 15:
            kind = "meter-bad"
        elif isinstance(gap, (int, float)) and gap <= 10:
            kind = "meter-ok"
        else:
            kind = "meter-info"
        html += (
            f'<tr{cls}><td>{esc(g["version"])}</td><td>{esc(g["release"])}</td>'
            f'<td class="num">{esc(g["gap_days"])}</td><td>{scale_meter(gap, 15, kind)}</td>'
            f'<td>{esc(fmt_date(g["date"]))}</td></tr>\n'
        )
    html += '</table>\n'
    html += '</div>\n'
    return html


def _active_streams(streams: list[dict]) -> list[dict]:
    """Streams with activity in the window, ordered for the Streams tables."""
    role_rank = {"stable": 0, "next": 1, "ci": 2, "nightly": 3, "legacy": 4, "other": 5}
    active = [
        stream for stream in streams
        if stream.get("total_releases") or stream.get("status") == "unavailable"
    ]
    active.sort(key=lambda s: (role_rank.get(s.get("role"), 9), s.get("stream") or ""))
    return active


def render_streams(data):
    html = '<div id="streams" class="section">\n'
    html += callout(
        "i",
        "What this tab shows.",
        "Each stream is a release pipeline (stable, next, CI, nightly, legacy). "
        "Use acceptance to see how often tags pass. "
        "Use job results for the CI jobs on stable, next, and legacy streams.",
    )
    active = _active_streams(data.get("stream_acceptance") or [])

    html += '<h2>Acceptance by stream' + def_link("acceptance_rate") + '</h2>\n'
    html += callout(
        "i",
        "Column meanings.",
        "Accepted = passed. Rejected = failed. Pending = not yet Accepted or Rejected (not counted in the rate). "
        "Acceptance = Accepted ÷ (Accepted + Rejected). Streams with no release in this window are omitted.",
    )
    html += '<table>\n<tr><th>Stream</th><th>Role</th><th>Accepted</th><th>Rejected</th><th>Pending</th><th>Acceptance</th></tr>\n'
    if not active:
        html += '<tr><td colspan="6">No active streams in this window.</td></tr>\n'
    for s in active:
        rate = s.get("acceptance_rate")
        rate_s = f"{rate}%" if rate is not None else "n/a"
        bar = share_meter(int(s.get("accepted") or 0), int(s.get("rejected") or 0), int(s.get("other") or 0))
        html += (
            f'<tr><td>{esc(s["stream"])}</td><td>{esc(s["role"])}</td>'
            f'<td class="num">{esc(s.get("accepted"))}</td><td class="num">{esc(s.get("rejected"))}</td>'
            f'<td class="num">{esc(s.get("other"))}</td>'
            f'<td class="num">{esc(rate_s)}{bar}</td></tr>\n'
        )
    html += '</table>\n'

    # Job detail is collected for stable / next / legacy only.
    job_streams = [
        s for s in active
        if s.get("role") in ("stable", "next", "legacy") or _job_result_status(s)[0] == "Listed"
    ]
    html += '<h2>Job results' + def_link("job_results") + '</h2>\n'
    html += callout(
        "i",
        "Why this matters.",
        "These are the blocking and informing CI jobs on each release. "
        "They show whether promotion checks are passing. Collected for stable, next, and legacy streams only.",
    )
    if not job_streams:
        html += callout("n", "No job-collecting streams in this window.", "")
    else:
        listed = [s for s in job_streams if _job_result_status(s)[0] == "Listed"]
        failed = [s for s in job_streams if _job_result_status(s)[0] == "Unavailable"]
        if failed and not listed:
            reasons = sorted({_job_result_status(s)[1] for s in failed})
            html += callout(
                "w",
                "Job results could not be read.",
                " ".join(reasons) if reasons else "Release detail pages failed.",
            )
        else:
            html += '<table>\n<tr><th>Stream</th><th>Role</th><th>Releases</th><th>Jobs</th></tr>\n'
            for s in job_streams:
                label, detail = _job_result_status(s)
                html += (
                    f'<tr><td>{esc(s["stream"])}</td><td>{esc(s["role"])}</td>'
                    f'<td class="num">{esc(s.get("total_releases") or 0)}</td>'
                    f'<td><b>{esc(label)}</b><div>{esc(detail)}</div></td></tr>\n'
                )
            html += '</table>\n'
            for s in listed:
                jobs = (s.get("job_matrix") or {}).get("jobs") or []
                html += f'<h3>{esc(s["stream"])}</h3>\n'
                html += (
                    '<table>\n<tr><th>Kind</th><th>Job</th><th>Succeeded</th>'
                    '<th>Failed</th><th>Unknown</th></tr>\n'
                )
                for j in jobs:
                    # Job names are plain text — Prow/job-result links expire and may not be public.
                    html += (
                        f'<tr><td>{esc(j["kind"])}</td><td>{esc(j["job"])}</td>'
                        f'<td class="num">{esc(j["succeeded"])}</td><td class="num">{esc(j["failed"])}</td>'
                        f'<td class="num">{esc(j["unknown"])}</td></tr>\n'
                    )
                html += '</table>\n'

    html += '</div>\n'
    return html


def _job_result_status(stream: dict) -> tuple[str, str]:
    """Say whether job counts were read, missing, or never requested."""
    if stream.get("status") == "unavailable":
        return "Unavailable", stream.get("error") or "Stream list could not be downloaded."
    if not stream.get("total_releases"):
        return "No releases", "No tags in this window."
    if stream.get("detail_skipped") or stream.get("role") in ("ci", "nightly"):
        jobs = (stream.get("job_matrix") or {}).get("jobs") or []
        if not jobs:
            return "Not collected", "Job lists are only pulled for stable, next, and legacy streams."
    if stream.get("detail_error"):
        return "Unavailable", stream["detail_error"]
    if stream.get("detail_failed"):
        return "Unavailable", "Release detail was not read, so job results are unavailable."
    jobs = (stream.get("job_matrix") or {}).get("jobs") or []
    if not jobs:
        return "None listed", "The detail page loaded and listed no blocking or informing jobs."
    return "Listed", f"{len(jobs)} jobs"


# Presentation-only limits for the Component Delivery tab.
RECENT_DELIVERY_LIMIT = 8


def measured_lead_rows(block: dict) -> list[dict]:
    """Rows with a measured delivery time, newest first by first stable date."""
    rows = [
        r for r in (block.get("rows") or [])
        if r.get("days_to_stable") is not None and r.get("first_stable_date")
    ]
    return sorted(rows, key=lambda r: r["first_stable_date"], reverse=True)


def recent_lead_rows(block: dict, limit: int = RECENT_DELIVERY_LIMIT) -> list[dict]:
    return measured_lead_rows(block)[:limit]


def latest_lead_row(block: dict) -> dict | None:
    rows = recent_lead_rows(block, limit=1)
    return rows[0] if rows else None


def _lead_table(
    block: dict,
    ready_key: str,
    label_key: str,
    rows: list[dict] | None = None,
    ready_metric_id: str = "",
    ready_heading: str = "Ready",
    days_heading: str = "Days",
    first_stable_date_heading: str = "First stable date",
) -> str:
    """Full-history table for audit. Provenance links stay on the version/source note path."""
    html = ""
    use_rows = rows if rows is not None else (block.get("rows") or [])
    if not use_rows and block.get("status") == "unavailable":
        return unavailable(block.get("reason") or "No releases")
    html += (
        f"<table>\n<tr><th>Version</th>"
        f"<th>{esc(ready_heading)}{def_link(ready_metric_id)}</th>"
        "<th>First stable release</th>"
        f"<th>{esc(first_stable_date_heading)}</th>"
        f"<th>{esc(days_heading)}</th><th>Note</th></tr>\n"
    )
    for row in use_rows:
        days = row.get("days_to_stable")
        note = row.get("note") or ""
        src = row.get("source_url") or ""
        source = row.get("source") or ""
        if source and src:
            note_html = f'{esc(note)}{" " if note else ""}<a href="{esc(src)}">{esc(source)}</a>'
        elif source:
            note_html = f'{esc(note)}{" · " if note else ""}{esc(source)}'
        else:
            note_html = esc(note)
        html += (
            f'<tr><td>{esc(row.get(label_key) or "")}</td>'
            f'<td>{esc(fmt_date(row.get(ready_key) or ""))}</td>'
            f'<td>{esc(row.get("first_stable") or "")}</td>'
            f'<td>{esc(fmt_date(row.get("first_stable_date") or ""))}</td>'
            f'<td class="num">{esc(days if days is not None else "—")}</td>'
            f'<td>{note_html}</td></tr>\n'
        )
    html += "</table>\n"
    return html


def render_lead_times(data):
    rebase = data.get("rebase_lead") or {}
    scos = data.get("scos_lead") or {}
    boot = data.get("boot_images") or {}
    k8s_recent = recent_lead_rows(rebase)
    scos_recent = recent_lead_rows(scos)
    k8s_latest = latest_lead_row(rebase)
    scos_latest = latest_lead_row(scos)

    html = '<div id="leadtimes" class="section">\n'
    html += "<h2>Component Delivery</h2>\n"
    html += (
        '<p class="delivery-intro">'
        "<b>Kubernetes publication to first stable OKD release</b> measures calendar days from "
        "the Kubernetes publish date on GitHub to the first accepted stable OKD release that "
        "contains that Kubernetes version. It does not measure source merge time, development "
        "duration, or customer rollout / observed cluster adoption. "
        "SCOS uses a separate clock from the CoreOS build-name date to the same kind of first "
        "accepted stable OKD release."
        "</p>\n"
    )
    html += (
        '<details class="delivery-details">'
        "<summary>How this is measured</summary>"
        "<p>"
        "There are two separate clocks. "
        "For Kubernetes, the interval starts when that version is published on GitHub. "
        "For SCOS, the interval starts on the date written into the CoreOS build name. "
        "Both end at the first accepted stable OKD release that includes that component. "
        "Rejected releases do not end the interval. "
        "Historical records may be used so the first stable release is the real first one, "
        "not only the first tag inside this report window."
        "</p></details>\n"
    )

    # Latest delivery cards only
    html += '<div class="stats">\n'
    if k8s_latest:
        html += stat_tile(
            f'{k8s_latest["days_to_stable"]}d',
            (
                f'Latest Kubernetes {k8s_latest.get("kubernetes_version")} · '
                f'stable {fmt_date(k8s_latest.get("first_stable_date") or "")}'
            ),
            sentence=True,
            metric_id="rebase_to_stable_hours",
        )
    else:
        html += stat_tile(
            "n/a",
            rebase.get("reason") or "Latest Kubernetes delivery unavailable",
            sentence=True,
            metric_id="rebase_to_stable_hours",
        )
    if scos_latest:
        html += stat_tile(
            f'{scos_latest["days_to_stable"]}d',
            (
                f'Latest SCOS {scos_latest.get("scos_build")} · '
                f'stable {fmt_date(scos_latest.get("first_stable_date") or "")}'
            ),
            sentence=True,
            metric_id="scos_to_stable_hours",
        )
    else:
        html += stat_tile(
            "n/a",
            scos.get("reason") or "Latest SCOS delivery unavailable",
            sentence=True,
            metric_id="scos_to_stable_hours",
        )
    html += "</div>\n"

    # Single recent-delivery graph (no duplicate HTML bars or recent tables)
    html += (
        f'<h2>Recent deliveries (last {RECENT_DELIVERY_LIMIT} each)'
        + def_link("rebase_to_stable_hours")
        + def_link("scos_to_stable_hours")
        + '</h2>\n'
    )
    chart = img_tag(
        "17_component_delivery.png",
        "Recent Kubernetes and SCOS delivery times in days, newest first",
    )
    if chart:
        html += chart
    elif not k8s_recent and not scos_recent:
        html += unavailable(
            rebase.get("reason")
            or scos.get("reason")
            or "No measured Kubernetes or SCOS deliveries."
        )
    else:
        html += callout(
            "n",
            "Chart image not built yet.",
            "Run generate_charts.py to refresh the recent-delivery graph. "
            f"Measured rows available: Kubernetes {len(k8s_recent)}, SCOS {len(scos_recent)}.",
        )

    # Installer boot images
    html += "<h2>Installer boot images" + def_link("boot_image_update") + "</h2>\n"
    html += callout(
        "i",
        "Installer boot-image cadence.",
        "This section tracks update timing in openshift/installer boot-image manifest files. "
        "It compares the OKD SCOS boot-image file with the RHEL boot-image files in the same "
        "directory. It is an installer boot-image cadence signal, not a general base-image or "
        "node-image lifecycle metric.",
    )
    if boot.get("status") == "unavailable" or not boot.get("rows"):
        html += unavailable(boot.get("reason") or "Installer boot image history has not been fetched.")
    else:
        html += '<div class="boot-cards">\n'
        for row in boot.get("rows") or []:
            html += (
                f'<div class="boot-card"><h3>{esc(row.get("label"))}</h3>'
                f'<div class="boot-meta">'
                f'<div>Last update: {esc(fmt_date(row.get("last_update") or ""))}</div>'
                f'<div>Days since update: {esc(row.get("days_since") if row.get("days_since") is not None else "—")}</div>'
                f'<div>Previous update wait: {esc(row.get("gap_days") if row.get("gap_days") is not None else "—")} days</div>'
                f'<div>Updates in window: {esc(row.get("updates_in_window"))}</div>'
                f'</div>'
                f'<div class="boot-build">Build: {esc(row.get("build") or "—")}</div>'
                f"</div>\n"
            )
        html += "</div>\n"
        html += (
            '<details class="delivery-details">'
            "<summary>Installer image details</summary>"
            "<p>These files live in openshift/installer. "
            "scos.json is the OKD boot image. coreos-rhel-10.json and coreos-rhel-9.json are the RHEL boot images.</p>\n"
        )
        html += (
            "<table>\n<tr><th>Image</th><th>File</th><th>Build in the file</th>"
            "<th>Last update</th><th>Days since that update</th>"
            "<th>Days since the update before that</th><th>Updates in this window</th></tr>\n"
        )
        for row in boot.get("rows") or []:
            html += (
                f'<tr><td>{esc(row.get("label"))}</td>'
                f'<td>{esc(row.get("path"))}</td>'
                f'<td>{esc(row.get("build") or "")}</td>'
                f'<td>{esc(fmt_date(row.get("last_update") or ""))}</td>'
                f'<td class="num">{esc(row.get("days_since") if row.get("days_since") is not None else "—")}</td>'
                f'<td class="num">{esc(row.get("gap_days") if row.get("gap_days") is not None else "—")}</td>'
                f'<td class="num">{esc(row.get("updates_in_window"))}</td></tr>\n'
            )
        html += "</table>\n</details>\n"

    # Full historical evidence
    html += "<h2>Historical evidence</h2>\n"
    html += callout(
        "i",
        "Audit trail.",
        "Full records stay available so the first stable release can be verified, "
        "including older tags used only to establish that first ship.",
    )
    html += (
        '<details class="delivery-details">'
        "<summary>View all Kubernetes delivery records</summary>\n"
    )
    html += _lead_table(
        rebase,
        "rebase_ready_at_utc",
        "kubernetes_version",
        ready_metric_id="rebase_ready_at",
        ready_heading="Kubernetes published",
        days_heading="Days to first stable OKD release",
        first_stable_date_heading="First stable date",
    )
    html += "</details>\n"
    html += (
        '<details class="delivery-details">'
        "<summary>View all SCOS delivery records</summary>\n"
    )
    html += _lead_table(
        scos,
        "scos_ready_at_utc",
        "scos_build",
        ready_metric_id="scos_ready_at",
        ready_heading="SCOS build date",
        days_heading="Days to first stable OKD release",
        first_stable_date_heading="First stable date",
    )
    html += "</details>\n"

    html += "</div>\n"
    return html


def _backlog_words(net):
    """Describe opened − closed without a signed number."""
    if net is None:
        return "—"
    if net > 0:
        return f"grew by {net}"
    if net < 0:
        return f"shrank by {abs(net)}"
    return "unchanged"


def _github_count(value):
    """Show a count, or an em dash when the value is missing (never invent zero)."""
    return "—" if value is None else str(value)


def _github_prev_line(value: str) -> str:
    return f'<div class="stat-prev">Previous quarter: {esc(value)}</div>'


def _github_stat_card(value, label, prev_value, metric_id="", sentence=False) -> str:
    classes = "stat-value" + (" sentence" if sentence else "")
    label_class = "stat-label plain" if sentence else "stat-label"
    return (
        f'<div class="stat"><div class="{classes}">{esc(value)}</div>'
        f'<div class="{label_class}">{esc(label)}{def_link(metric_id)}</div>'
        f'{_github_prev_line(prev_value)}</div>'
    )


def render_github_insights(data):
    html = '<div id="issues" class="section">\n'
    gh = data.get("github")
    if not gh:
        html += unavailable("GitHub insights unavailable.")
        html += '</div>\n'
        return html

    q = (gh.get("insights") or {}).get("quarter") or {}
    this_q = q.get("this_quarter") or {}
    prev_q = q.get("previous_quarter") or {}
    this_label = this_q.get("label") or "This quarter"
    prev_label = prev_q.get("label") or "Last quarter"

    if this_q.get("partial") and this_q.get("end"):
        period_line = (
            f"{this_label}, through {fmt_date(this_q['end'])} · Compared with {prev_label}"
        )
    else:
        period_line = f"{this_label} · Compared with {prev_label}"

    html += "<h2>GitHub issue health</h2>\n"
    html += f'<p class="github-health-sub">{esc(period_line)}</p>\n'

    opened = this_q.get("opened")
    closed = this_q.get("closed")
    backlog = this_q.get("net_backlog_change")
    still_open = this_q.get("still_open_from_period")
    prev_opened = prev_q.get("opened")
    prev_closed = prev_q.get("closed")
    prev_backlog = prev_q.get("net_backlog_change")
    prev_still_open = prev_q.get("still_open_from_period")

    html += '<div class="stats">\n'
    html += _github_stat_card(
        _github_count(opened),
        "Opened",
        _github_count(prev_opened),
        "github_quarter_volume",
    )
    html += _github_stat_card(
        _github_count(closed),
        "Closed",
        _github_count(prev_closed),
        "github_quarter_volume",
    )
    html += _github_stat_card(
        _backlog_words(backlog),
        "Backlog change",
        _backlog_words(prev_backlog),
        "github_net_backlog_change",
        sentence=True,
    )
    html += _github_stat_card(
        _github_count(still_open),
        "Still open from quarter",
        _github_count(prev_still_open),
        "github_still_open_from_quarter",
    )
    html += "</div>\n"

    def days(value):
        return "—" if value is None else f"{value:g}d"

    def pct(value):
        return "—" if value is None else f"{value:g}%"

    html += "<h3>Quality signals</h3>\n"
    html += (
        "<table>\n"
        "<tr><th>Metric</th><th>This quarter</th><th>Last quarter</th></tr>\n"
        f'<tr><td>Average time to close{def_link("github_avg_resolve_days")}</td>'
        f'<td class="num">{esc(days(this_q.get("avg_resolve_days")))}</td>'
        f'<td class="num">{esc(days(prev_q.get("avg_resolve_days")))}</td></tr>\n'
        f'<tr><td>Needs triage / unlabeled{def_link("github_unlabeled_needs_info_share")}</td>'
        f'<td class="num">{esc(pct(this_q.get("unlabeled_needs_info_share")))}</td>'
        f'<td class="num">{esc(pct(prev_q.get("unlabeled_needs_info_share")))}</td></tr>\n'
        "</table>\n"
    )

    if gh.get("errors"):
        html += callout("w", "Fetch warnings.", "; ".join(e.get("error", "") for e in gh["errors"][:3]))

    html += "<h2>Linked Jira</h2>\n"
    if gh.get("jira_verification_status") == "unavailable":
        html += unavailable(
            gh.get("jira_verification_reason")
            or "Jira credentials are not configured. Verified links are unavailable."
        )
    links = gh.get("cross_links") or []
    if not links:
        html += callout(
            "n",
            "No verified Jira links.",
            "A structured Jira key is shown here after the public Jira issue loads. Text mentions stay under Unverified Jira text.",
        )
    else:
        html += '<table>\n<tr><th>GitHub</th><th>Jira</th><th>Jira summary</th><th>How verified</th></tr>\n'
        for lk in links[:50]:
            html += (
                f'<tr><td><a href="{esc(lk["github_url"])}">{esc(lk["github_title"])}</a></td>'
                f'<td><a href="{esc(lk["jira_url"])}">{esc(lk["jira_key"])}</a></td>'
                f'<td>{esc(lk.get("jira_summary") or "")}</td>'
                f'<td>{esc(_link_label(lk.get("link_reason")))}</td></tr>\n'
            )
        html += "</table>\n"

    html += "<h2>Unverified Jira text</h2>\n"
    triage = gh.get("jira_triage") or []
    if not triage:
        html += callout("n", "No unverified Jira text.", "Text-only keys and failed checks are listed here.")
    else:
        html += '<table>\n<tr><th>GitHub</th><th>Key</th><th>Why it is not linked</th></tr>\n'
        for lk in triage[:50]:
            html += (
                f'<tr><td><a href="{esc(lk.get("github_url") or "#")}">{esc(lk.get("github_title") or "")}</a></td>'
                f'<td>{esc(lk.get("jira_key") or "")}</td>'
                f'<td>{esc(_link_label(lk.get("link_reason")))}</td></tr>\n'
            )
        html += "</table>\n"

    html += "</div>\n"
    return html


def _top_versions_with_others(versions, denom, limit=4):
    """Keep the top `limit` versions by count; fold the rest into Others."""
    rows = [(str(name), int(count or 0)) for name, count in (versions or [])]
    rows.sort(key=lambda item: (-item[1], item[0]))
    top = rows[:limit]
    rest = rows[limit:]
    if rest:
        other_count = sum(count for _, count in rest)
        top.append(("Others", other_count))
    out = []
    for name, count in top:
        share = round(count / denom * 100, 1) if denom else 0.0
        out.append((name, count, share))
    return out


def render_telemetry_trends(trends) -> str:
    """Render precomputed trends.answers / points / operator_spikes — no recalculation."""
    html = '<h2>Telemetry trends — last 12 months' + def_link("telemetry_trends") + '</h2>\n'
    if not trends or not isinstance(trends, dict):
        html += unavailable(
            "No trends payload in telemetry.json. Re-fetch Snowflake telemetry "
            "(run_report.py without --skip-fetch) to populate the last-12-months series."
        )
        html += '<hr class="divider">\n'
        html += '<h2>Current snapshot</h2>\n'
        return html

    points = trends.get("points") or []
    answers = trends.get("answers") or {}
    spikes = trends.get("operator_spikes") or []
    if not points and not answers:
        html += unavailable(
            "Trends payload is empty. Re-fetch Snowflake telemetry to rebuild the 12-month series."
        )
        html += '<hr class="divider">\n'
        html += '<h2>Current snapshot</h2>\n'
        return html

    end_iso = (points[-1].get("date") if points else "") or ""
    window = trends.get("activity_window_days") or 28
    end_label = fmt_date(end_iso) if end_iso else "the snapshot date"
    html += callout(
        "w",
        "How to read active reporting clusters.",
        "Active reporting clusters are clusters with a valid OKD-version observation in the "
        f"previous {window} days. A change can reflect real cluster population, reporting "
        "coverage, delayed ingestion, or query/filter changes; it does not establish the cause.",
    )
    html += callout(
        "i",
        "How is it changing?",
        f"Last 12 monthly snapshots (through {end_label}). "
        f"Active = reported a valid OKD version in the prior {window} days.",
    )

    pop = answers.get("population") or {}
    mix = answers.get("older_vs_newer") or {}
    spike_ans = answers.get("operator_spikes") or {}

    html += '<div class="stats">\n'
    if pop:
        html += stat_tile(
            f'{pop.get("start", "n/a")} → {pop.get("end", "n/a")}',
            f'Active reporting clusters ({fmt_month(pop.get("start_date") or "")} → '
            f'{fmt_month(pop.get("end_date") or "")})',
            "blue",
            "active_reporting_cluster",
            sentence=True,
        )
    if mix:
        html += stat_tile(
            f'{_fmt_share(mix.get("start_older_share"))} → {_fmt_share(mix.get("end_older_share"))}',
            "Older-version share",
            "orange",
            "telemetry_older_newer_share",
            sentence=True,
        )
        html += stat_tile(
            f'{_fmt_share(mix.get("start_newer_share"))} → {_fmt_share(mix.get("end_newer_share"))}',
            "5.x-or-newer share",
            "green",
            "telemetry_older_newer_share",
            sentence=True,
        )
    spike_count = spike_ans.get("count")
    if spike_count:
        spike_value = str(spike_count)
        spike_color = "orange"
    else:
        spike_value = "None detected"
        spike_color = ""
    html += stat_tile(
        spike_value,
        "Operator spikes detected",
        spike_color,
        "operator_spike",
        sentence=True,
    )
    html += '</div>\n'

    if points:
        html += '<table>\n'
        html += (
            '<tr><th>Month</th><th>Active clusters</th><th>Monthly change</th>'
            '<th>Older share</th><th>5.x-or-newer share</th></tr>\n'
        )
        for p in points:
            html += (
                f'<tr><td>{esc(fmt_month(p.get("date") or ""))}</td>'
                f'<td class="num">{esc(p.get("active_reporting_clusters"))}</td>'
                f'<td class="num">{esc(_fmt_change(p.get("cluster_change_from_previous")))}</td>'
                f'<td class="num">{esc(_fmt_share(p.get("older_share")))}</td>'
                f'<td class="num">{esc(_fmt_share(p.get("newer_share")))}</td></tr>\n'
            )
        html += '</table>\n'
        html += img_tag(
            "18_telemetry_older_newer_share.png",
            "Older vs 5.x-or-newer share over 12 months",
        )
        html += img_tag(
            "19_telemetry_cluster_growth.png",
            "Active reporting clusters over 12 months",
        )

    html += '<h3>Operator spikes</h3>\n'
    if spikes:
        html += (
            '<table>\n<tr><th>Operator</th><th>Prior baseline</th>'
            '<th>Current count / share</th><th>Increase</th></tr>\n'
        )
        for s in spikes:
            prior = f'{s.get("first_count", 0)} ({_fmt_share(s.get("first_share"))})'
            current = f'{s.get("last_count", 0)} ({_fmt_share(s.get("last_share"))})'
            gain = s.get("share_gain")
            increase = _fmt_share(gain) if gain is not None else "n/a"
            html += (
                f'<tr><td>{esc(s.get("name"))}</td>'
                f'<td class="num">{esc(prior)}</td>'
                f'<td class="num">{esc(current)}</td>'
                f'<td class="num">{esc(increase)}</td></tr>\n'
            )
        html += '</table>\n'
    else:
        html += callout("n", "None detected.", "No operator met the spike threshold over the last 12 points.")

    html += '<hr class="divider">\n'
    html += '<h2>Current snapshot</h2>\n'
    return html


def render_telemetry(data):
    html = '<div id="telemetry" class="section">\n'
    t = data.get("telemetry")
    if not t:
        html += unavailable("Snowflake telemetry was not included in this build.")
        html += '</div>\n'
        return html
    if t.get("status") == "unavailable":
        html += unavailable(t.get("reason") or "Snowflake telemetry query failed.")
        html += callout(
            "i",
            "Tables waiting on Snowflake.",
            "Active reporting count, clusters on 5.0, version mix, and operator popularity "
            "stay blank until Snowflake returns rows.",
        )
        html += '</div>\n'
        return html

    if t.get("snapshot_stale"):
        age = t.get("snapshot_age_days")
        snap = t.get("snapshot_at")
        if not snap:
            detail = (
                "snapshot_at is missing or unparseable; treated as stale. "
                "Refresh data/telemetry.json with local Snowflake SSO and commit the public "
                "aggregate snapshot. The report still publishes with this snapshot."
            )
        else:
            detail = (
                f"snapshot_at={esc(snap)}"
                + (f" ({age} days old)." if age is not None else ".")
                + " Refresh data/telemetry.json with local Snowflake SSO and commit the public "
                "aggregate snapshot. The report still publishes with this snapshot."
            )
        html += callout(
            "w",
            "Telemetry snapshot is stale.",
            detail,
        )

    html += render_telemetry_trends(t.get("trends") or {})

    denom = t.get("active_reporting_clusters") or t.get("unique_clusters") or 0

    on_50 = 0
    for name, count in t.get("versions") or []:
        if str(name) == "5.0":
            on_50 = int(count or 0)
            break
    on_50_share = round(on_50 / denom * 100, 1) if denom else None

    html += callout(
        "i",
        "Reporting clusters.",
        f'Snapshot/activity window: {t.get("activity_window_days", 28)} days. '
        f'{t.get("snapshot_label") or ""}',
    )
    html += '<div class="stats">\n'
    html += stat_tile(f'{denom:,}', "Active reporting", "blue", "active_reporting_cluster")
    html += stat_tile(
        f"{on_50:,}",
        "On 5.0",
        "green",
        "clusters_on_5_0",
    )
    if on_50_share is not None:
        html += stat_tile(f"{on_50_share}%", "Share on 5.0", "blue", "clusters_on_5_0")
    html += '</div>\n'

    if t.get("versions"):
        html += '<h2>Version snapshot' + def_link("version_snapshot") + '</h2>\n'
        html += '<p class="subtitle">Top 4 versions by cluster count; everything else is Others.</p>\n'
        html += '<table>\n<tr><th>Version</th><th>Clusters</th><th>Share</th></tr>\n'
        for name, count, share in _top_versions_with_others(t["versions"], denom, limit=4):
            html += f'<tr><td>{esc(name)}</td><td>{esc(count)}</td><td>{esc(share)}%</td></tr>\n'
        html += '</table>\n'

    # Operators
    html += '<h2>Operator popularity (community signal)' + def_link("operator_popularity") + '</h2>\n'
    pop = t.get("operator_popularity")
    ops = (pop or {}).get("ranked") if pop else None
    if ops:
        html += callout(
            "i",
            "Community packaging candidates.",
            (pop or {}).get("callout")
            or "Ranked by cluster count and share of active reporting clusters.",
        )
        html += '<table>\n<tr><th>#</th><th>Operator</th><th>Clusters</th><th>Share</th></tr>\n'
        shown = ops[:40]
        for i, o in enumerate(shown, 1):
            html += (
                f'<tr><td>{i}</td><td>{esc(o["name"])}</td><td>{esc(o["cluster_count"])}</td>'
                f'<td>{esc(o.get("share"))}%</td></tr>\n'
            )
        rest = ops[40:]
        if rest:
            rest_count = sum(int(o.get("cluster_count") or 0) for o in rest)
            rest_share = round(sum(float(o.get("share") or 0) for o in rest), 1)
            html += (
                f'<tr><td></td><td>Remaining {len(rest)} operators</td>'
                f'<td>{esc(rest_count)}</td><td>{esc(rest_share)}%</td></tr>\n'
            )
        html += '</table>\n'
    elif t.get("top_operators"):
        html += '<table>\n<tr><th>#</th><th>Operator</th><th>Clusters</th><th>Share</th></tr>\n'
        tops = t["top_operators"]
        for i, (name, count) in enumerate(tops[:40], 1):
            share = round(count / denom * 100, 1) if denom else 0
            html += f'<tr><td>{i}</td><td>{esc(name)}</td><td>{esc(count)}</td><td>{esc(share)}%</td></tr>\n'
        rest = tops[40:]
        if rest:
            rest_count = sum(int(c or 0) for _, c in rest)
            rest_share = round(rest_count / denom * 100, 1) if denom else 0
            html += (
                f'<tr><td></td><td>Remaining {len(rest)} operators</td>'
                f'<td>{esc(rest_count)}</td><td>{esc(rest_share)}%</td></tr>\n'
            )
        html += '</table>\n'
    else:
        html += unavailable("No operator data.")

    html += '</div>\n'
    return html


def render_dictionary(data):
    html = '<div id="dictionary" class="section">\n'
    html += '<h2>Metric dictionary</h2>\n'
    meta = data.get("dictionary_meta") or {}
    tz = meta.get("timezone_display") or "UTC"
    pct = meta.get("percentile_method") or "nearest-rank"
    html += callout(
        "i",
        "How to use this section.",
        "Every KPI on the report links here with defn. "
        "Prefer an unavailable state over a guessed number. "
        f"Dates display in {tz}; percentiles use {pct}. "
        "Time scopes differ by tab — see Time scopes in this report at the top of the page.",
    )
    defs = data.get("metric_definitions") or []
    if not defs:
        html += unavailable("metric_definitions.yaml not loaded.")
    else:
        for d in defs:
            mid = d.get("id") or ""
            html += f'<h3 id="def-{esc(mid)}">{esc(d.get("name") or mid)}</h3>\n'
            html += '<table>\n'
            html += f'<tr><td>ID</td><td><code>{esc(mid)}</code></td></tr>\n'
            html += f'<tr><td>Meaning</td><td>{esc(d.get("plain_english"))}</td></tr>\n'
            html += f'<tr><td>Denominator</td><td>{esc(d.get("denominator"))}</td></tr>\n'
            html += f'<tr><td>Source</td><td>{esc(d.get("source"))}</td></tr>\n'
            html += f'<tr><td>Inclusion</td><td>{esc(d.get("inclusion"))}</td></tr>\n'
            html += f'<tr><td>Owner</td><td>{esc(d.get("owner"))}</td></tr>\n'
            html += '</table>\n'

    dq = data.get("data_quality") or {}
    html += '<h2>Data quality</h2>\n'
    html += callout(
        "i" if dq.get("status") == "pass" else "w",
        f'Status: {dq.get("status")}',
        dq.get("explanation") or "",
    )
    html += '</div>\n'
    return html


def build_html(data):
    label = data["date_range"]["long_label"]
    title = "OKD Insights"
    generated = data.get("generated_at_utc") or ""
    tabs = [
        ("executive", "Summary"),
        ("predictability", "Predictability"),
        ("streams", "Streams &amp; Jobs"),
        ("leadtimes", "Component Delivery"),
        ("issues", "Issues"),
        ("telemetry", "Telemetry &amp; Operators"),
        ("dictionary", "Dictionary"),
    ]

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(title)} — {esc(label)}</title>
{render_css()}
</head>
<body>
<div class="container">
  <h1>{esc(title)}</h1>
  <p class="subtitle">Generated {esc(generated)} UTC</p>
  {render_scope_note(data)}
  <div class="tabs">
"""
    for i, (tab_id, tab_label) in enumerate(tabs):
        active = " active" if i == 0 else ""
        html += (
            f'    <button type="button" class="tab{active}" data-tab="{tab_id}" '
            f'onclick="showTab(\'{tab_id}\')">{tab_label}</button>\n'
        )
    html += "  </div>\n\n"
    html += render_executive(data)
    html += render_predictability(data)
    html += render_streams(data)
    html += render_lead_times(data)
    html += render_github_insights(data)
    html += render_telemetry(data)
    html += render_dictionary(data)

    html += f"""
  <div class="footer">
    Generated at {esc(data.get("generated_at_utc"))} UTC.
    Schema provenance: {esc((data.get("provenance") or {}).get("schema_version"))}.
    Prefer unavailable over misleading KPIs.
  </div>
</div>
<script>
function resolveTabId(id) {{
  if (id === 'github') return 'issues';
  if (id === 'summary') return 'executive';
  return id;
}}
function showTab(id) {{
  id = resolveTabId(id);
  document.querySelectorAll('.section').forEach(function (s) {{ s.classList.remove('active'); }});
  document.querySelectorAll('.tab').forEach(function (t) {{ t.classList.remove('active'); }});
  var section = document.getElementById(id);
  if (section) section.classList.add('active');
  var tab = document.querySelector('.tab[data-tab="' + id + '"]');
  if (tab) tab.classList.add('active');
}}
function openDefinition(evt, metricId) {{
  if (evt) evt.preventDefault();
  showTab('dictionary');
  document.querySelectorAll('.def-current').forEach(function (el) {{ el.classList.remove('def-current'); }});
  var target = document.getElementById('def-' + metricId);
  if (!target) return;
  target.classList.add('def-current');
  target.scrollIntoView({{behavior: 'smooth', block: 'start'}});
}}
document.addEventListener('click', function (evt) {{
  var link = evt.target.closest && evt.target.closest('a.def-link');
  if (!link) return;
  var href = link.getAttribute('href') || '';
  if (href.indexOf('#def-') !== 0) return;
  openDefinition(evt, href.slice(5));
  if (window.location.hash !== href) history.replaceState(null, '', href);
}});
function openFromHash() {{
  var hash = window.location.hash || '';
  if (hash.indexOf('#def-') === 0) {{
    openDefinition(null, hash.slice(5));
    return;
  }}
  if (hash.length > 1) {{
    var id = resolveTabId(hash.slice(1));
    if (document.querySelector('.tab[data-tab="' + id + '"]')) showTab(id);
  }}
}}
window.addEventListener('DOMContentLoaded', openFromHash);
window.addEventListener('hashchange', openFromHash);
</script>
</body>
</html>"""
    return html


def main():
    global _charts_dir
    parser = argparse.ArgumentParser(description="Build OKD insights HTML report")
    parser.add_argument("--data-dir", default=os.path.join(SCRIPT_DIR, "data"))
    parser.add_argument("--charts-dir", default=_charts_dir)
    parser.add_argument("--output", help="Output HTML path")
    args = parser.parse_args()
    _charts_dir = args.charts_dir

    okd_path = os.path.join(args.data_dir, "okd_releases.json")
    if not os.path.exists(okd_path):
        print(f"ERROR: {okd_path} not found.", file=sys.stderr)
        sys.exit(1)

    telemetry_path = os.path.join(args.data_dir, "telemetry.json")
    github_path = os.path.join(args.data_dir, "github_health.json")

    data = load_and_compute(
        okd_path,
        telemetry_path if os.path.exists(telemetry_path) else None,
        github_path if os.path.exists(github_path) else None,
    )

    if args.output:
        dest = args.output
    else:
        dest = os.path.join(SCRIPT_DIR, "..", "public", "index.html")

    os.makedirs(os.path.dirname(os.path.abspath(dest)) or ".", exist_ok=True)
    html = build_html(data)
    with open(dest, "w") as f:
        f.write(html)
    print(f"Written: {dest}")
    print(f"Size: {os.path.getsize(dest) / 1024:.0f} KB")


if __name__ == "__main__":
    main()
