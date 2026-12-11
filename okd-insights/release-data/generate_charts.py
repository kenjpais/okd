#!/usr/bin/env python3
"""Generate chart PNGs from validated derived report data (no independent business logic)."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from report_data import load_and_compute

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Default next to the published HTML (run_report.py passes this explicitly).
OUT = os.path.join(os.path.dirname(SCRIPT_DIR), "public", "charts")

plt.rcParams.update({
    "figure.facecolor": "white",
    "axes.facecolor": "#fafbfc",
    "axes.edgecolor": "#d0d7de",
    "axes.grid": True,
    "grid.color": "#e8ecf0",
    "grid.alpha": 0.7,
    "font.family": "sans-serif",
    "font.size": 10,
    "axes.titlesize": 13,
    "axes.titleweight": "bold",
})

GREEN = "#2d8a54"
RED = "#c03030"
BLUE = "#2c5aa0"
ORANGE = "#d08020"


def main():
    parser = argparse.ArgumentParser(description="Generate OKD report charts")
    parser.add_argument("--data-dir", default=os.path.join(SCRIPT_DIR, "data"))
    parser.add_argument("--output-dir", default=OUT)
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)
    out = args.output_dir

    okd_path = os.path.join(args.data_dir, "okd_releases.json")
    if not os.path.exists(okd_path):
        print(f"ERROR: {okd_path} not found.", file=sys.stderr)
        sys.exit(1)

    github_path = os.path.join(args.data_dir, "github_health.json")
    telemetry_path = os.path.join(args.data_dir, "telemetry.json")

    data = load_and_compute(
        okd_path,
        telemetry_path if os.path.exists(telemetry_path) else None,
        github_path if os.path.exists(github_path) else None,
    )
    label = data["date_range"]["label"]
    monthly = data["okd_monthly"]
    cadence = data["okd_cadence"]

    # 1. Monthly accepted-stable volume (same predicate as Summary tile)
    if monthly["months"]:
        fig, ax = plt.subplots(figsize=(7, 3.5))
        x = np.arange(len(monthly["months"]))
        accepted_stable = monthly.get("accepted_stable") or monthly.get("accepted") or []
        rejected = monthly.get("rejected") or []
        ax.bar(x, accepted_stable, color=GREEN, label="Accepted stable releases", width=0.5)
        ax.bar(x, rejected, bottom=accepted_stable, color=RED, label="Rejected tags", width=0.5)
        ax.set_xticks(x)
        ax.set_xticklabels(monthly["months"])
        ax.set_ylabel("Releases")
        ax.set_title(f"OKD monthly stable release volume ({label})")
        ax.legend(loc="upper right")
        plt.tight_layout()
        plt.savefig(f"{out}/01_monthly_volume.png", dpi=180)
        plt.close()

    # 3. Per-stream cadence run chart
    fig, ax = plt.subplots(figsize=(8, 3.5))
    colors = [BLUE, ORANGE, GREEN, RED, "#6f42c1"]
    plotted = False
    for i, row in enumerate(cadence.get("per_stream") or []):
        values = row.get("values") or []
        if not values:
            continue
        plotted = True
        xs = list(range(1, len(values) + 1))
        ax.plot(xs, values, marker="o", label=row["version"], color=colors[i % len(colors)])
    if plotted:
        # Draw each threshold once (not once per release line).
        ax.axhline(10, color=GREEN, linestyle=":", linewidth=1.5, label="Target ≤10 days")
        ax.axhline(15, color=RED, linestyle="--", linewidth=1.5, label="Late >15 days")
        ax.set_xlabel("Completed interval number (1 = oldest)")
        ax.set_ylabel("Days")
        ax.set_title("Completed release-to-release intervals by release line")
        ax.legend()
    else:
        ax.text(
            0.5, 0.5, "No completed release-to-release intervals",
            ha="center", va="center", transform=ax.transAxes,
        )
        ax.set_title("Completed release-to-release intervals by release line")
    plt.tight_layout()
    plt.savefig(f"{out}/03_cadence.png", dpi=180)
    plt.close()

    # 17. Recent component delivery (presentation of derived lead rows only)
    from build_html_report import RECENT_DELIVERY_LIMIT, recent_lead_rows

    k8s_rows = recent_lead_rows(data.get("rebase_lead") or {}, limit=RECENT_DELIVERY_LIMIT)
    scos_rows = recent_lead_rows(data.get("scos_lead") or {}, limit=RECENT_DELIVERY_LIMIT)
    fig, ax = plt.subplots(figsize=(8, 4.5))
    labels = []
    values = []
    colors = []
    for row in k8s_rows:
        labels.append(str(row.get("kubernetes_version") or ""))
        values.append(int(row["days_to_stable"]))
        colors.append(BLUE)
    for row in scos_rows:
        labels.append(str(row.get("scos_build") or ""))
        values.append(int(row["days_to_stable"]))
        colors.append("#6f42c1")
    if labels:
        y = np.arange(len(labels))
        ax.barh(y, values, color=colors, height=0.6)
        ax.set_yticks(y)
        ax.set_yticklabels(labels, fontsize=8)
        ax.invert_yaxis()
        ax.set_xlabel("Days (Ready → first stable)")
        ax.set_title(f"Recent deliveries (last {RECENT_DELIVERY_LIMIT} each)")
        ax.legend(
            handles=[
                plt.Line2D([0], [0], color=BLUE, lw=6, label="Kubernetes"),
                plt.Line2D([0], [0], color="#6f42c1", lw=6, label="SCOS"),
            ],
            loc="lower right",
            fontsize=8,
        )
    else:
        ax.text(0.5, 0.5, "No measured deliveries", ha="center", va="center", transform=ax.transAxes)
        ax.set_title("Recent component deliveries")
    plt.tight_layout()
    plt.savefig(f"{out}/17_component_delivery.png", dpi=180)
    plt.close()

    # 18–19. Telemetry trends (render existing points only — no recomputation)
    trends = ((data.get("telemetry") or {}).get("trends") or {})
    trend_points = trends.get("points") or []
    if trend_points:
        labels = []
        for p in trend_points:
            try:
                labels.append(date.fromisoformat(str(p.get("date") or "")[:10]).strftime("%b %y"))
            except ValueError:
                labels.append(str(p.get("date") or "")[:7])
        x = np.arange(len(trend_points))

        fig, ax = plt.subplots(figsize=(8, 3.5))
        older = [p.get("older_share") if p.get("older_share") is not None else float("nan") for p in trend_points]
        newer = [p.get("newer_share") if p.get("newer_share") is not None else float("nan") for p in trend_points]
        ax.plot(x, older, marker="o", color=ORANGE, label="Older share")
        ax.plot(x, newer, marker="o", color=GREEN, label="5.x-or-newer share")
        ax.set_xticks(x)
        ax.set_xticklabels(labels, rotation=45, ha="right")
        ax.set_ylabel("Share (%)")
        ax.set_ylim(0, 100)
        ax.set_title("Older vs 5.x-or-newer share (12 months)")
        ax.legend(loc="best")
        plt.tight_layout()
        plt.savefig(f"{out}/18_telemetry_older_newer_share.png", dpi=180)
        plt.close()

        fig, ax = plt.subplots(figsize=(8, 3.5))
        active = [p.get("active_reporting_clusters") or 0 for p in trend_points]
        ax.plot(x, active, marker="o", color=BLUE, label="Active reporting clusters")
        ax.set_xticks(x)
        ax.set_xticklabels(labels, rotation=45, ha="right")
        ax.set_ylabel("Clusters")
        ax.set_title("Active reporting cluster growth (12 months)")
        ax.legend(loc="best")
        plt.tight_layout()
        plt.savefig(f"{out}/19_telemetry_cluster_growth.png", dpi=180)
        plt.close()

    print(f"Charts written to {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
