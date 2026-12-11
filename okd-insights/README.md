# okd-insights

OKD release health, GitHub issues, and Snowflake cluster telemetry — published from this fork to GitHub Pages.

Lives under `okd-insights/` in [kenjpais/okd](https://github.com/kenjpais/okd). A **monthly** GitHub Actions workflow builds the HTML report and deploys it with Pages.

GitHub Pages for a private repository is not private by itself. Turn on Pages access control before sharing the URL if the page must stay internal (it includes cluster telemetry). All committed report aggregates may be public — never commit raw cluster IDs.

## Report

- Workflow: [`.github/workflows/publish-insights.yml`](../.github/workflows/publish-insights.yml) (repo root)
- Schedule: **monthly** (06:15 UTC on the 1st), plus `workflow_dispatch` and pushes that touch `okd-insights/**`
- Window: `ytd` (1 Jan → run day, UTC). Summary accepted-stable / acceptance tiles use the **previous calendar quarter**.
- In Actions: **releases + GitHub Issues are fetched live**. Snowflake is **not** queried in CI (no service account / SSO). Telemetry comes from the committed snapshot [`release-data/data/telemetry.json`](release-data/data/telemetry.json).

```bash
cd okd-insights/release-data
pip install -r requirements.txt
python3 run_report.py --preset ytd
# writes ../public/index.html
```

Enable **Settings → Pages → Source: GitHub Actions** on https://github.com/kenjpais/okd after the first workflow run.

### Refresh Snowflake telemetry (monthly, local SSO)

Actions cannot open the Snowflake browser login. A maintainer refreshes the public aggregate snapshot monthly on a machine where `snow` SSO works, then commits through normal review:

```bash
cd okd-insights/release-data
# Example: YTD through today UTC (adjust start if needed)
python3 fetch_telemetry.py --start-date 2026-01-01 --end-date "$(date -u +%F)" > data/telemetry.json
# Validate JSON before commit
python3 -c 'import json; json.load(open("data/telemetry.json")); print("ok")'
git add data/telemetry.json
git commit -m "Update Snowflake telemetry snapshot"
git push
```

Expectations:

- Commit only **public aggregates** (no raw `CLUSTER_ID` lists).
- CI fails if `telemetry.json` is missing or invalid JSON.
- CI **warns** (does not fail) when `snapshot_at` is more than **35 days** old; refresh monthly to avoid that warning.
- A push that updates `okd-insights/release-data/data/telemetry.json` triggers a Pages rebuild. Or run **Actions → Publish OKD Insights → Run workflow**.

## Contents

- [`release-data/`](release-data/) — fetch adapters, metric definitions, HTML report generator, tests
- [`public/`](public/) — Pages output (`index.html`; generated, not required in git)

## Offline demo / tests

```bash
cd okd-insights/release-data
pip install -r requirements.txt
pytest -q
python3 run_report.py --offline --output /tmp/okd-insights-demo.html
```
