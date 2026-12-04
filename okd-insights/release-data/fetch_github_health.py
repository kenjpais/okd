#!/usr/bin/env python3
"""Fetch OKD GitHub issue health and verify Jira links."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import yaml

from config_loader import load_jira_approvals
from release_client import make_ssl_context

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_CTX = make_ssl_context()

# Labels that mean "waiting on reporter" for the unlabeled/needs-info share.
NEEDS_INFO_LABELS = {
    "needs-info",
    "needs-information",
    "triage/needs-info",
    "triage/needs-information",
}


def _headers(token: Optional[str]) -> dict:
    h = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "okd-insights/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def github_get(url: str, token: Optional[str]) -> Any:
    req = urllib.request.Request(url, headers=_headers(token))
    try:
        with urllib.request.urlopen(req, context=_CTX, timeout=45) as resp:
            return json.loads(resp.read().decode()), dict(resp.headers)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"GitHub HTTP {e.code} for {url}: {body}") from e


def paginate(url: str, token: Optional[str], max_pages: int = 10) -> list:
    items = []
    for _ in range(max_pages):
        data, headers = github_get(url, token)
        if isinstance(data, list):
            items.extend(data)
        elif isinstance(data, dict) and "items" in data:
            items.extend(data["items"])
        else:
            break
        link = headers.get("Link") or headers.get("link") or ""
        next_url = None
        for part in link.split(","):
            if 'rel="next"' in part:
                next_url = part[part.find("<") + 1:part.find(">")]
                break
        if not next_url:
            break
        url = next_url
    return items


EXCLUDED_KEY_PREFIXES = ("CVE-", "RHSA-", "UTF-")
BROWSE_KEY_RE = re.compile(r"https://issues\.redhat\.com/browse/([A-Z][A-Z0-9]+-\d+)")
VERIFIED_REASONS = {"verified_remotelink", "verified_public_issue", "verified_approval"}


def is_jira_key(key: str) -> bool:
    return bool(key) and not key.startswith(EXCLUDED_KEY_PREFIXES)


def _keys_in(text: str, pattern: str) -> list[str]:
    if not text:
        return []
    return [k for k in re.findall(pattern, text) if is_jira_key(k)]


def split_jira_mentions(title: str, body: str, pattern: str) -> tuple[list[str], list[str]]:
    """Structured keys come from a ### Jira form section or a browse URL.

    Any other match is text-only. CVE and RHSA ids are not Jira keys.
    """
    body = body or ""
    structured: set[str] = set()
    form = re.search(r"(?ims)^###\s+Jira\s*$\n?(.*?)(?=^###\s|\Z)", body)
    if form:
        structured.update(_keys_in(form.group(1), pattern))
    structured.update(k for k in BROWSE_KEY_RE.findall(body) if is_jira_key(k))
    text_only = set(_keys_in(f"{title or ''}\n{body}", pattern)) - structured
    return sorted(structured), sorted(text_only)


def evaluate_link(
    *,
    structured: bool,
    credentials_available: bool,
    issue_found: bool,
    remote_urls: list[str] | None,
    github_url: str,
    approved: bool,
) -> str:
    """Decide whether one candidate key is a verified link or still needs triage."""
    if not structured:
        return "text_only"
    wanted = (github_url or "").rstrip("/")
    if issue_found:
        for url in remote_urls or []:
            if (url or "").rstrip("/") == wanted:
                return "verified_remotelink"
        return "verified_public_issue"
    if approved:
        return "verified_approval"
    if not credentials_available:
        return "verification_unavailable"
    return "not_found"


def approval_for(approvals: list, github_url: str, key: str) -> dict | None:
    wanted = (github_url or "").rstrip("/")
    for row in approvals or []:
        if (
            (row.get("github_url") or "").rstrip("/") == wanted
            and row.get("jira_key") == key
            and row.get("owner")
        ):
            return row
    return None


class JiraAuthError(RuntimeError):
    pass


def _jira_auth_headers() -> tuple[str, dict]:
    """Public Jira issues can be read without a token. A token is added when one is set."""
    base = (os.environ.get("JIRA_BASE_URL") or "https://issues.redhat.com").rstrip("/")
    token = os.environ.get("JIRA_API_TOKEN") or ""
    email = os.environ.get("JIRA_EMAIL") or ""
    headers = {"Accept": "application/json", "User-Agent": "okd-insights/1.0"}
    if token and email:
        raw = base64.b64encode(f"{email}:{token}".encode()).decode()
        headers["Authorization"] = f"Basic {raw}"
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    return base, headers


def _jira_get(url: str, headers: dict):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, context=_CTX, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise JiraAuthError(f"Jira HTTP {e.code}") from e
        if e.code == 404:
            return None
        raise


def fetch_jira_issue(base: str, key: str, headers: dict) -> dict | None:
    quoted = urllib.parse.quote(key, safe="")
    data = _jira_get(f"{base}/rest/api/2/issue/{quoted}?fields=summary,status", headers)
    if not isinstance(data, dict):
        return None
    fields = data.get("fields") or {}
    status = (fields.get("status") or {}).get("name")
    return {
        "key": data.get("key") or key,
        "summary": fields.get("summary"),
        "status": status,
    }


def fetch_remote_urls(base: str, key: str, headers: dict) -> list[str]:
    quoted = urllib.parse.quote(key, safe="")
    data = _jira_get(f"{base}/rest/api/2/issue/{quoted}/remotelink", headers)
    urls = []
    if isinstance(data, list):
        for item in data:
            url = ((item or {}).get("object") or {}).get("url")
            if url:
                urls.append(url)
    return urls


def is_release_critical(item: dict, sources: dict) -> bool:
    labels = [l["name"] if isinstance(l, dict) else str(l) for l in item.get("labels") or []]
    label_l = {l.lower() for l in labels}
    for lab in sources.get("release_critical_labels") or []:
        if lab.lower() in label_l:
            return True
    milestone = item.get("milestone") or {}
    title = milestone.get("title") or ""
    for pat in sources.get("release_critical_milestone_patterns") or []:
        if title and re.search(pat, title):
            return True
    return False


def parse_dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def days_between(a: Optional[datetime], b: Optional[datetime]) -> Optional[float]:
    if not a or not b:
        return None
    return round((b - a).total_seconds() / 86400.0, 1)


def calendar_quarter_bounds(day: date) -> tuple[date, date, str]:
    """Return inclusive [start, end] and label for the calendar quarter containing day."""
    q = (day.month - 1) // 3
    start = date(day.year, q * 3 + 1, 1)
    if q == 3:
        end = date(day.year, 12, 31)
    else:
        end = date(day.year, (q + 1) * 3 + 1, 1) - timedelta(days=1)
    return start, end, f"Q{q + 1} {day.year}"


def previous_quarter_bounds(day: date) -> tuple[date, date, str]:
    this_start, _, _ = calendar_quarter_bounds(day)
    return calendar_quarter_bounds(this_start - timedelta(days=1))


def _in_range(value: Optional[str], start: date, end: date) -> bool:
    return bool(value) and start.isoformat() <= value[:10] <= end.isoformat()


def _is_unlabeled_or_needs_info(item: dict) -> bool:
    labels = [str(lab).lower() for lab in (item.get("labels") or [])]
    if not labels:
        return True
    return any(lab in NEEDS_INFO_LABELS for lab in labels)


def summarize_issue_activity(items: list[dict], start: date, end: date) -> dict:
    """Return issue-flow metrics scoped to an inclusive date window.

    Resolution time uses issues *closed* in the window (not every open issue),
    so a quarterly scorecard is not inflated by still-open backlog.
    """
    opened = [it for it in items if _in_range(it.get("created_at"), start, end)]
    closed = [it for it in items if _in_range(it.get("closed_at"), start, end)]
    # Cohort still open as of the period end (not live "now"), so prior-quarter
    # comparisons stay historically fair even after later closures.
    still_open_from_period = [
        it for it in opened
        if not it.get("closed_at") or it["closed_at"][:10] > end.isoformat()
    ]
    unlabeled_needs = [it for it in opened if _is_unlabeled_or_needs_info(it)]
    resolution_days = [
        days_between(parse_dt(it.get("created_at")), parse_dt(it.get("closed_at")))
        for it in closed
    ]
    resolution_days = [value for value in resolution_days if value is not None and value >= 0]
    resolved_within_30 = sum(value <= 30 for value in resolution_days)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "opened": len(opened),
        "closed": len(closed),
        "net_backlog_change": len(opened) - len(closed),
        "still_open_from_period": len(still_open_from_period),
        "unlabeled_needs_info_count": len(unlabeled_needs),
        "unlabeled_needs_info_share": (
            round(len(unlabeled_needs) / len(opened) * 100, 1) if opened else None
        ),
        "avg_resolve_days": (
            round(sum(resolution_days) / len(resolution_days), 1) if resolution_days else None
        ),
        "n_resolved_with_duration": len(resolution_days),
        # Backward-compatible aliases used by older report HTML / tests.
        "opened_in_window": len(opened),
        "closed_in_window": len(closed),
        "net_issue_change": len(opened) - len(closed),
        "avg_resolution_days": (
            round(sum(resolution_days) / len(resolution_days), 1) if resolution_days else None
        ),
        "median_resolution_days": (
            round(statistics.median(resolution_days), 1) if resolution_days else None
        ),
        "resolved_within_30d_share": (
            round(resolved_within_30 / len(resolution_days) * 100, 1) if resolution_days else None
        ),
    }


def build_quarter_insights(items: list[dict], report_end: date) -> dict:
    """Scorecard for this calendar quarter and the previous one (raw values only).

    The current quarter is clipped to report_end when that quarter is still in
    progress (e.g. YTD ending mid-November uses Oct 1–report_end as "this quarter").
    No quarter-over-quarter deltas are computed.
    """
    this_start, this_full_end, this_label = calendar_quarter_bounds(report_end)
    this_end = min(this_full_end, report_end)
    prev_start, prev_end, prev_label = previous_quarter_bounds(report_end)

    this = summarize_issue_activity(items, this_start, this_end)
    prev = summarize_issue_activity(items, prev_start, prev_end)
    this["label"] = this_label
    this["partial"] = this_end < this_full_end
    prev["label"] = prev_label
    prev["partial"] = False
    return {"this_quarter": this, "previous_quarter": prev}


def main():
    parser = argparse.ArgumentParser(description="Fetch GitHub issue health and verify Jira links")
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--end-date", required=True)
    parser.add_argument("--config", default=os.path.join(SCRIPT_DIR, "github_sources.yaml"))
    args = parser.parse_args()

    start = date.fromisoformat(args.start_date)
    end = date.fromisoformat(args.end_date)
    # Include the previous calendar quarter so both columns use real issue records.
    prev_q_start, _, _ = previous_quarter_bounds(end)
    fetch_start = min(start, prev_q_start)
    with open(args.config) as f:
        sources = yaml.safe_load(f) or {}
    token = os.environ.get(sources.get("token_env") or "GITHUB_TOKEN")
    jira_pat = sources.get("jira_key_pattern") or r"[A-Z][A-Z0-9]+-\d+"
    browse = sources.get("jira_browse_base") or "https://issues.redhat.com/browse"

    all_items = []
    errors = []
    for repo in sources.get("repos") or []:
        print(f"Fetching issues for {repo}...", file=sys.stderr)
        q = (
            f"repo:{repo} is:issue created:{fetch_start.isoformat()}..{end.isoformat()}"
        )
        url = "https://api.github.com/search/issues?" + urllib.parse.urlencode({
            "q": q, "per_page": "100", "sort": "created", "order": "desc",
        })
        try:
            found = paginate(url, token, max_pages=5)
        except Exception as e:
            errors.append({"repo": repo, "error": str(e)})
            print(f"  ERROR: {e}", file=sys.stderr)
            continue

        # Closures may have been opened earlier; cover this and last quarter.
        q_closed = (
            f"repo:{repo} is:issue is:closed "
            f"closed:{fetch_start.isoformat()}..{end.isoformat()}"
        )
        url_closed = "https://api.github.com/search/issues?" + urllib.parse.urlencode({
            "q": q_closed, "per_page": "100", "sort": "updated", "order": "desc",
        })
        try:
            closed_items = paginate(url_closed, token, max_pages=5)
        except Exception as e:
            closed_items = []
            errors.append({"repo": repo, "error": f"closed fetch: {e}"})

        # also open issues created before window still open
        q_open = f"repo:{repo} is:issue is:open"
        url_open = "https://api.github.com/search/issues?" + urllib.parse.urlencode({
            "q": q_open, "per_page": "100", "sort": "created", "order": "asc",
        })
        try:
            open_items = paginate(url_open, token, max_pages=3)
        except Exception as e:
            open_items = []
            errors.append({"repo": repo, "error": f"open fetch: {e}"})

        seen = set()
        for item in found + closed_items + open_items:
            if item.get("pull_request"):
                continue
            number = item.get("number")
            key = f"{repo}#{number}"
            if key in seen:
                continue
            seen.add(key)
            labels = [l["name"] if isinstance(l, dict) else str(l) for l in item.get("labels") or []]
            body = item.get("body") or ""
            title = item.get("title") or ""
            jira_keys, jira_text_keys = split_jira_mentions(title, body, jira_pat)
            critical = is_release_critical(item, sources)
            created = item.get("created_at")
            closed = item.get("closed_at")
            all_items.append({
                "repo": repo,
                "number": number,
                "url": item.get("html_url"),
                "title": title,
                "state": item.get("state"),
                "labels": labels,
                "milestone": (item.get("milestone") or {}).get("title"),
                "created_at": created,
                "closed_at": closed,
                "updated_at": item.get("updated_at"),
                "jira_keys": jira_keys,
                "jira_text_keys": jira_text_keys,
                "release_critical": critical,
                "age_days_open": days_between(parse_dt(created), parse_dt(closed) or datetime.now(timezone.utc)),
            })

    if errors and not all_items:
        print("ERROR: GitHub issue fetch failed and returned no issues", file=sys.stderr)
        sys.exit(1)

    jira_base, jira_headers = _jira_auth_headers()
    credentials_available = True
    approvals = load_jira_approvals()
    jira_meta = {}
    auth_failed = False
    structured_pairs = []
    for it in all_items:
        for key in it.get("jira_keys") or []:
            structured_pairs.append((it, key))
    for it, key in structured_pairs:
        if key in jira_meta or auth_failed:
            continue
        print(f"Verifying Jira {key}...", file=sys.stderr)
        try:
            issue = fetch_jira_issue(jira_base, key, jira_headers)
            urls = fetch_remote_urls(jira_base, key, jira_headers) if issue else []
        except Exception as exc:
            auth_failed = True
            credentials_available = False
            print(f"Jira verification unavailable: {exc}", file=sys.stderr)
            continue
        if issue:
            jira_meta[key] = {**issue, "remote_urls": urls, "fetch_status": "ok"}
        else:
            jira_meta[key] = {"key": key, "fetch_status": "not_found", "remote_urls": []}

    if auth_failed:
        verification_status = "unavailable"
        verification_reason = "The public Jira API refused the request. Verified links are unavailable."
    else:
        verification_status = "ok"
        verification_reason = None

    critical = [it for it in all_items if it.get("release_critical")]

    cross_links = []
    triage = []

    def _consider(it, key, structured):
        meta = jira_meta.get(key) or {}
        approved = approval_for(approvals, it.get("url") or "", key) is not None
        reason = evaluate_link(
            structured=structured,
            credentials_available=credentials_available,
            issue_found=meta.get("fetch_status") == "ok",
            remote_urls=meta.get("remote_urls") or [],
            github_url=it.get("url") or "",
            approved=approved,
        )
        canonical = meta.get("key") or key
        row = {
            "github_url": it["url"],
            "github_title": it["title"],
            "jira_key": canonical,
            "jira_url": f"{browse}/{canonical}",
            "jira_summary": meta.get("summary"),
            "jira_status": meta.get("status"),
            "release_critical": it.get("release_critical", False),
            "link_reason": reason,
        }
        if reason in VERIFIED_REASONS:
            cross_links.append(row)
        else:
            triage.append(row)

    for it in all_items:
        for key in it.get("jira_keys") or []:
            _consider(it, key, True)
        for key in it.get("jira_text_keys") or []:
            _consider(it, key, False)

    activity = summarize_issue_activity(all_items, start, end)
    quarter = build_quarter_insights(all_items, end)
    doc = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "report_start_utc": start.isoformat(),
        "report_end_utc": end.isoformat(),
        "errors": errors,
        "insights": {
            **activity,
            "open_now": sum(1 for it in all_items if it.get("state") == "open"),
            "quarter": quarter,
        },
        "blockers": {
            "metric_id": "release_critical_issue",
            "open_count": sum(1 for it in critical if it.get("state") == "open"),
        },
        "jira_verification_status": verification_status,
        "jira_verification_reason": verification_reason,
        "cross_links": cross_links,
        "jira_triage": triage,
        "jira": jira_meta,
        "issues": all_items,
    }
    print(json.dumps(doc, indent=2))


if __name__ == "__main__":
    main()
