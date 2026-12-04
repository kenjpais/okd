# okd-insights

OKD release health, GitHub issues, and Snowflake cluster telemetry — published from this fork to GitHub Pages.

Lives under `okd-insights/` in [kenjpais/okd](https://github.com/kenjpais/okd). A quarterly GitHub Actions workflow builds the HTML report and deploys it with Pages.

GitHub Pages for a private repository is not private by itself. Turn on Pages access control before sharing the URL if the page must stay internal (it includes cluster telemetry).

## Report

- Workflow: [`.github/workflows/publish-insights.yml`](../.github/workflows/publish-insights.yml) (repo root)
- Schedule: **quarterly** (06:15 UTC on 1 Jan / 1 Apr / 1 Jul / 1 Oct), plus `workflow_dispatch` and pushes that touch `okd-insights/**`
- Window: `ytd` (1 Jan → run day, UTC)
- In Actions: **releases + GitHub Issues are fetched live**. Snowflake is **not** queried in CI (no service account / SSO). Telemetry comes from the committed snapshot [`release-data/data/telemetry.json`](release-data/data/telemetry.json).

```bash
cd okd-insights/release-data
pip install -r requirements.txt
python3 run_report.py --preset ytd
# writes ../public/index.html
```

Enable **Settings → Pages → Source: GitHub Actions** on https://github.com/kenjpais/okd after the first workflow run. Expected site URL shape: `https://kenjpais.github.io/okd/`.

### Refresh Snowflake telemetry (local SSO)

Actions cannot open the Snowflake browser login. Refresh the committed snapshot on a machine where `snow` SSO works, then commit:

```bash
cd okd-insights/release-data
# Use the same date window you care about (example: YTD through today UTC)
python3 fetch_telemetry.py --start-date 2026-01-01 --end-date "$(date -u +%F)" > data/telemetry.json
git add data/telemetry.json
git commit -m "Update Snowflake telemetry snapshot"
git push
```

A push that updates `okd-insights/release-data/data/telemetry.json` triggers a Pages rebuild. Or run **Actions → Publish OKD Insights → Run workflow**.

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
