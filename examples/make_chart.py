"""Render docs/before_after.png from the numbers demo.py measured."""
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(HERE, "docs", "results.json")
OUTPUT = os.path.join(HERE, "docs", "before_after.png")
NEWLINE = chr(10)

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_SOFT = "#52514e"
GRID = "#dedcd6"
ARM_KEYS = [
    ("stat_1_thread", "one query per path", "#2a78d6"),
    ("stat_pooled", "one query per path, %d threads", "#eb6834"),
    ("enumerate_all", "enumerate every directory", "#1baf7a"),
    ("bulkstat_plan", "bulkstat plan", "#eda100"),
]


def load():
    with open(RESULTS, "r", encoding="utf-8") as handle:
        return json.load(handle)


def main():
    data = load()
    workers = data["cost_model"]["stat_workers"]
    global ARMS
    ARMS = [(key, name % workers if "%d" in name else name, colour) for key, name, colour in ARM_KEYS]
    workloads = data["workloads"]
    labels = ["%s\n%d paths, %d dirs" % (w["name"], w["paths"], w["directories"]) for w in workloads]

    figure = plt.figure(figsize=(14.5, 7.4), facecolor=SURFACE)
    grid = figure.add_gridspec(1, 2, width_ratios=[1.85, 1.0], wspace=0.42,
                               left=0.165, right=0.965, top=0.79, bottom=0.155)
    left = figure.add_subplot(grid[0, 0], facecolor=SURFACE)
    right = figure.add_subplot(grid[0, 1], facecolor=SURFACE)

    rows = list(range(len(workloads)))[::-1]
    for row, workload in zip(rows, workloads):
        times = workload["timings_ms"]
        values = [times[key] for key, _, _ in ARMS]
        left.plot([min(values), max(values)], [row, row], color=GRID, linewidth=2, zorder=1,
                  solid_capstyle="round")
        for (key, _, colour) in ARMS:
            left.plot(times[key], row, "o", color=colour, markersize=11,
                      markeredgecolor=SURFACE, markeredgewidth=2, zorder=3)
        best = min(values)
        slowest = max(values)
        left.annotate("%.1f ms" % times["bulkstat_plan"], (times["bulkstat_plan"], row),
                      textcoords="offset points", xytext=(0, 13), ha="center",
                      fontsize=9.5, color=INK, fontweight="bold")
        left.annotate("%.1f ms" % slowest, (slowest, row), textcoords="offset points",
                      xytext=(12, -4), ha="left", fontsize=9, color=INK_SOFT)
        if best < times["bulkstat_plan"]:
            left.annotate("%.1f ms" % best, (best, row), textcoords="offset points",
                          xytext=(-12, -4), ha="right", fontsize=9, color=INK_SOFT)

    left.set_yticks(rows[::-1])
    left.set_yticklabels(labels[::-1], fontsize=10, color=INK)
    left.set_xscale("log")
    left.set_xlabel("wall clock to resolve the whole path set, milliseconds (log scale)",
                    fontsize=10, color=INK_SOFT)
    left.set_xlim(0.55, 11000)
    left.set_ylim(-0.7, len(workloads) - 0.3)
    left.grid(axis="x", color=GRID, linewidth=0.8, zorder=0)
    left.set_axisbelow(True)
    for side in ("top", "right", "left"):
        left.spines[side].set_visible(False)
    left.spines["bottom"].set_color(GRID)
    left.tick_params(colors=INK_SOFT, length=0)
    left.set_title("Eight real path sets on one machine, best of 3 interleaved repeats",
                   fontsize=11, color=INK, loc="left", pad=14)

    penalties = []
    for key, name, colour in ARMS:
        worst = 1.0
        where = ""
        for workload in workloads:
            times = workload["timings_ms"]
            best = min(times[other] for other, _, _ in ARMS)
            ratio = times[key] / best
            if ratio > worst:
                worst, where = ratio, workload["name"]
        penalties.append((name, worst, colour, where))

    positions = list(range(len(penalties)))[::-1]
    for position, (name, worst, colour, where) in zip(positions, penalties):
        right.barh(position, worst, height=0.5, color=colour, zorder=3)
        right.annotate("%.2fx" % worst, (worst, position), textcoords="offset points",
                       xytext=(9, 0), va="center", fontsize=12, color=INK, fontweight="bold")
    right.set_yticks(positions[::-1])
    right.set_yticklabels([name + NEWLINE + "worst on " + where for name, _, _, where in penalties][::-1],
                          fontsize=9.5, color=INK)
    right.set_xlim(0, 68)
    right.set_xticks([0, 10, 20, 30, 40, 50, 60])
    right.set_xticklabels(["0", "10x", "20x", "30x", "40x", "50x", "60x"])
    right.set_xlabel("worst case slowdown against the best strategy",
                     fontsize=10, color=INK_SOFT)
    right.grid(axis="x", color=GRID, linewidth=0.8, zorder=0)
    right.set_axisbelow(True)
    for side in ("top", "right", "left"):
        right.spines[side].set_visible(False)
    right.spines["bottom"].set_color(GRID)
    right.tick_params(colors=INK_SOFT, length=0)
    right.set_title("Committing to one primitive is unsafe", fontsize=11, color=INK,
                    loc="left", pad=14)

    handles = [plt.Line2D([], [], marker="o", linestyle="", markersize=10, color=colour,
                          markeredgecolor=SURFACE, markeredgewidth=2, label=name)
               for _, name, colour in ARMS]
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.165, 0.945),
                  ncol=4, frameon=False, fontsize=10, labelcolor=INK, handletextpad=0.4,
                  columnspacing=1.8)
    figure.suptitle("Resolving Windows file metadata: one query per path, or one call per directory",
                    fontsize=14, color=INK, x=0.165, ha="left", y=0.972, fontweight="bold")
    figure.text(0.165, 0.035,
                "Same metadata, verified field for field against a per path loop on every path set. "
                "Measured on %d logical processors, %s." % (data["cpu_count"], data["generated"]),
                fontsize=9, color=INK_SOFT, ha="left")
    figure.savefig(OUTPUT, dpi=170, facecolor=SURFACE)
    print("wrote", OUTPUT)
    for name, worst, _, where in penalties:
        print("  %-34s worst %.2fx %s" % (name, worst, where))


if __name__ == "__main__":
    main()
