# OKD Release Data & Insights Report

Scripts that build one OKD insights report: release cadence, stream acceptance, rebase/SCOS lead times, GitHub issues with verified Jira links, and Snowflake telemetry.

## Quick start

```bash
cd release-data
pip install -r requirements.txt

# Full local report (SSO Snowflake + live releases/GitHub). Writes ../public/index.html
python3 run_report.py --preset ytd

# CI-style: live releases/GitHub, reuse committed data/telemetry.json
python3 run_report.py --preset ytd --skip-telemetry-fetch

# Offline demo from fixtures
python3 run_report.py --offline --output /tmp/okd-insights-demo.html
pytest -q
```

Release streams come from the live catalog `GET /api/v1/releasestreams/all`. There is no checked-in stream list. Every id matching `N-scos-stable` feeds cadence. `N-scos-next` is the try-out list. Ids ending in `-nightly` are nightly, `X.Y.Z-0.okd-scos` ids are CI, and `4-stable` is kept as its own non-SCOS list.

GitHub issues are fetched from `okd-project/okd` only. A Jira key written in the issue form, or an `issues.redhat.com/browse/...` link, is checked against the public Jira API. No Jira token is required. A token is used only when `JIRA_API_TOKEN` is set. Text mentions stay in triage.

Snowflake uses the `snow` CLI connection `red_hat_telemetry` (local SSO / external browser). A failed query is reported as unavailable and is not shown as zero clusters. GitHub Actions does not call Snowflake; it reuses the committed `data/telemetry.json` snapshot (`--skip-telemetry-fetch`).

## Success metrics covered

- Accepted stable releases (regular_stable + minor + patch) for the previous calendar quarter on Summary; monthly chart uses the same predicate
- Per-line completed release-to-release intervals (YTD), with P50 / average / % ≤10 days / >15 days, plus days since release (open interval excluded from stats)
- Release counts by class (regular / minor / hotfix / rejected / exceptional)
- Kubernetes publication to first stable OKD release (GitHub publish → first accepted stable containing that version)
- SCOS build date → first stable OKD release
- Installer boot-image cadence in `scos.json`, compared with RHEL files `coreos-rhel-10.json` and `coreos-rhel-9.json` (not a general base/node image lifecycle)
- Release-critical blockers (the narrow label and milestone rule) as a Summary count beside open GitHub issues
- Stream acceptance on fetched tags, and job results
- Verified Jira links and a separate triage list on the Issues tab
- Adoption by the major.minor that was actually observed, and operator popularity
- Metric dictionary (from `metric_definitions.yaml`)

## Config files

| File | Purpose |
|------|---------|
| `metric_definitions.yaml` | Dictionary / KPI contracts |
| `release_overrides.yaml` | Manual release classification |
| `release_exceptions.yaml` | Recorded line reasons, including the 4.22 stop |
| `scos_events.yaml` | Optional correction for a CoreOS build date |
| `github_sources.yaml` | Repository, critical labels, Jira pattern |
| `jira_link_approvals.yaml` | One-way approvals when Jira has no remote link |

## Data flow

```
run_report.py
  ├── fetch_releases.py       → data/okd_releases.json      (live in CI)
  ├── fetch_github_health.py  → data/github_health.json     (live in CI)
  ├── fetch_telemetry.py      → data/telemetry.json         (local SSO; committed for CI)
  ├── generate_charts.py      → ../public/charts/*.png
  └── build_html_report.py    → ../public/index.html
```

A fetch, chart build, or HTML build that fails does not replace the previous output file, and `run_report.py` exits non-zero.

`data/telemetry.json` is tracked in git for **monthly** Pages publishes (local SSO refresh; CI warns if `snapshot_at` is >35 days old). Other files under `data/` stay gitignored. Never commit raw cluster IDs.

Optional future authenticated refresh may attach aggregate `diagnostics` (new / returning / missing cluster counts, version changers, daily valid-observation volume) — never raw IDs.

## Requirements

- Python 3.10+
- `pip install -r requirements.txt`
- Optional: `GITHUB_TOKEN` (higher GitHub API rate limits)
- Optional: `JIRA_API_TOKEN` and `JIRA_EMAIL` when a public Jira read is not enough
- `oc` on PATH, used to read the Kubernetes version and CoreOS build inside each stable release
- Local only: Snowflake CLI `snow` with connection `red_hat_telemetry` (SSO) when refreshing `data/telemetry.json`
