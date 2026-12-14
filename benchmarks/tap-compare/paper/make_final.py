"""Tables A and B, the backend table and the two scaling figures of the paper,
from the published run directories under docs/performance/ of this repository.

It writes the tables into ./tables and the figures into ./figures of the
current directory; --tables and --out name other destinations. It reads only
the run directories, so it runs from anywhere. From the root of this
repository:

    uv run --no-project --with matplotlib python \
        benchmarks/tap-compare/paper/make_final.py \
        --tables <dir for the tables> --out <dir for the figures> \
        --run-ab docs/performance/20261117T003742Z-d360fb1e-tap-compare \
        --run-a  docs/performance/20261117T203446Z-d360fb1e-tap-compare \
                 docs/performance/20261123T081838Z-0809d7b3-tap-compare \
        --run-b  docs/performance/20261119T203938Z-19e19fcb-tap-compare \
                 docs/performance/20261123T145609Z-0809d7b3-tap-compare \
        --scaling docs/performance/20261120T184934Z-61542dc1-tap-compare-scaling \
                  docs/performance/20261123T213856Z-0809d7b3-tap-compare-scaling \
                  docs/performance/20261124T020908Z-fb71a9ae-tap-compare-scaling \
        --replicas docs/performance/20260910T084557Z-716fe2a1-tap-compare-scaling

Each run directory carries index.md (per-class tables with the publisher's
verdicts), summary.csv (one row per rung) and resources.csv (the sampler
joined to each rung). Tables take their numbers from index.md, so the paper
prints what the reports printed. Figures are computed from the CSVs.

--run-a, --run-b and --scaling take one or more directories. A later
directory's rows replace an earlier one's for the same server (and tier), and
the verdicts of the combined cells are computed here from the summary.csv
rows with the protocol's tie rule.

With no arguments the script runs a self-check on synthetic rows into a
temporary directory and writes nothing.
"""

import argparse
import csv
import math
import re
import statistics as st
import tempfile
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

plt.rcParams.update(
    {"font.size": 8, "axes.titlesize": 8, "legend.fontsize": 6.5, "pdf.fonttype": 42}
)
DBLW = 7.1
VOID = ("void", "invalid")  # this script's word and the published reports' word
CLASSES = ["Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07", "Q10", "Q11", "Q12", "Q13", "mix"]
SHORT = {
    "argus": "argus",
    "dachs": r"\dachs",
    "egernia": r"\egernia",
    "skycell": "skycell",
    "pgsphere": r"pg\_sphere",
}


# --------------------------------------------------------------------- tables
def read_report(path, name=lambda target: target.split("-")[0]):
    """index.md -> {(fmt, cls, c): {"argus": (rps, ci, p95), ..., "verdict": str}}."""
    txt = Path(path, "index.md").read_text()
    cells, order = {}, {}
    for fmt in ("csv", "votable"):
        block = txt[txt.index(f"\n## {fmt}\n") :]
        block = block[: block.index("\n## ", 4)]
        head = next(ln for ln in block.splitlines() if ln.startswith("| class |"))
        header = [h.strip() for h in head.strip("|").split("|")]
        cols = [h.split(" rps")[0] for h in header if h.endswith(" rps")]
        order[fmt] = [name(c) for c in cols]
        for line in block.splitlines():
            if not re.match(r"^\| (Q\d\d|mix) \|", line):
                continue
            f = [c.strip() for c in line.strip("|").split("|")]
            cell = {"verdict": name(f[-1])}
            for i, target in enumerate(cols):
                rps, p95 = f[2 + 2 * i], f[3 + 2 * i]
                cell[name(target)] = (rps.split(" ±")[0], rps.split(" ±")[1], p95.split(" ±")[0])
            cells[(fmt, f[0], int(f[1]))] = cell
    return cells, order["csv"]


def server_of(row):
    return row["target"].split("-")[0]


def merge_rows(paths, filename):
    """Rows of `filename` over several run directories.

    A later directory replaces an earlier one per (server, tier).
    """
    rows = []
    for path in [paths] if isinstance(paths, (str, Path)) else paths:
        with open(Path(path, filename), newline="") as f:
            new = list(csv.DictReader(f))
        taken = {(server_of(x), x.get("tier", "")) for x in new}
        rows = [x for x in rows if (server_of(x), x.get("tier", "")) not in taken] + new
    return rows


def verdict(rows):
    """The protocol's rule on one cell's rungs: void, a server's name, or tie.

    The same rule as tap_compare/publish.py, which calls a void cell "invalid".
    """
    if any(x["generator_guard_ok"] != "True" for x in rows):
        return "void"
    stats = []
    for server in sorted({server_of(x) for x in rows}):
        mine = [x for x in rows if server_of(x) == server]
        if any(float(x["error_fraction"]) > 0.01 for x in mine):
            continue  # above the error ceiling: cannot win
        xs = [float(x["rps"]) for x in mine]
        half = 4.303 * st.stdev(xs) / math.sqrt(len(xs))
        stats.append((st.mean(xs), st.mean(xs) - half, st.mean(xs) + half, server))
    if not stats:
        return "void"  # every server was above the error ceiling
    stats.sort(reverse=True)
    best, rest = stats[0], stats[1:]
    # A server alone below the error ceiling wins: `rest` is empty and all() holds.
    return best[3] if all(best[1] > x[2] and best[0] >= 1.1 * x[0] for x in rest) else "tie"


def read_reports(paths):
    """Cells of several reports of one grid, with the verdicts of the combined rungs."""
    cells, servers = read_report(paths[0])
    if len(paths) == 1:
        return cells, servers
    for path in paths[1:]:
        for key, cell in read_report(path)[0].items():
            cells[key].update({k: v for k, v in cell.items() if k != "verdict"})
    rows = merge_rows(paths, "summary.csv")
    for (fmt, cls, c), cell in cells.items():
        cell["verdict"] = verdict(
            [
                x
                for x in rows
                if (x["response_format"], x["query_class"], x["concurrency"]) == (fmt, cls, str(c))
            ]
        )
    return cells, servers


def tally(cells):
    out = {}
    for cell in cells.values():
        out[cell["verdict"]] = out.get(cell["verdict"], 0) + 1
    return out


def table(cells, servers, c, source, out: Path):
    """One LaTeX table: every class and format at concurrency c, three servers."""
    lines = [
        "% Generated by benchmarks/tap-compare/paper/make_final.py (egernia repository)"
        f" from {source}",
        f"% Rows: the report's own numbers at c={c}; the tally counts all {len(cells)} cells.",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{3.2pt}",
        r"\begin{tabular}{ll" + "rr" * len(servers) + "l}",
        r"\toprule",
        " & ".join(
            ["Class", "Fmt."]
            + [rf"\multicolumn{{2}}{{c}}{{{SHORT[s]}}}" for s in servers]
            + ["Verdict"]
        )
        + r" \\",
        " & ".join(["", ""] + [r"\rps & p95"] * len(servers) + [""]) + r" \\",
        r"\midrule",
    ]
    classes = [q for q in CLASSES if ("csv", q, c) in cells]
    for cls in classes:
        for fmt in ("csv", "votable"):
            cell = cells[(fmt, cls, c)]
            row = [cls if fmt == "csv" else "", "CSV" if fmt == "csv" else "VOT"]
            for s in servers:
                rps, ci, p95 = cell[s]
                ci = ci.replace("%", r"\%")  # the report prints an error rate beside a failing cell
                row += [rf"{rps}\,\pm\,{ci}".replace(r"\,\pm\,", r"$\,\pm\,$"), p95]
            row.append(SHORT.get(cell["verdict"], "void" if cell["verdict"] in VOID else "tie"))
            lines.append(" & ".join(row) + r" \\")
        if cls != classes[-1]:
            lines.append(r"\addlinespace[1pt]")
    t = tally(cells)
    order = [s for s in ("egernia", "argus", "dachs", "skycell", "pgsphere") if s in servers]
    counts = ", ".join(f"{SHORT[s]} {t.get(s, 0)}" for s in order) + f", ties {t.get('tie', 0)}"
    void = sum(t.get(v, 0) for v in VOID)
    if void:  # none in the published runs, so their footers are unchanged
        counts += f", void {void}"
    lines += [
        r"\midrule",
        rf"\multicolumn{{{2 + 2 * len(servers) + 1}}}{{l}}{{All {len(cells)} cells "
        rf"($c \in \{{1, 4, 8, 32\}}$, both formats): {counts}.}} \\",
        r"\bottomrule",
        r"\end{tabular}",
    ]
    out.write_text("\n".join(lines) + "\n")
    return t


# -------------------------------------------------------------------- figures
def load_csvs(paths):
    return merge_rows(paths, "summary.csv"), merge_rows(paths, "resources.csv")


def mean(rows, key, **kw):
    xs = [
        float(x[key])
        for x in rows
        if all(x[k] == str(v) for k, v in kw.items()) and x[key] not in ("", "nan")
    ]
    return st.mean(xs) if xs else float("nan")


def interval(rows, key, **kw):
    """95% Student-t half-width for exactly three archived repetitions."""
    selected = [x for x in rows if all(x[k] == str(v) for k, v in kw.items())]
    if any(x.get("generator_guard_ok", "True") != "True" for x in selected):
        return float("nan"), float("nan")
    xs = [float(x[key]) for x in selected if x[key] not in ("", "nan")]
    if len(xs) != 3:
        raise ValueError(f"Expected three repetitions: {kw}, got {len(xs)}")
    return st.mean(xs), 4.303 * st.stdev(xs) / math.sqrt(3)


def fig_scaling(path, out: Path):
    """Three servers against the resource tier: throughput, cores used, CPU per request."""
    s, r = load_csvs(path)
    tiers = sorted({int(x["tier"]) for x in s})
    targets = sorted(
        {x["target"] for x in s}
    )  # egernia's target names its backend; match on the server
    servers = [
        (next(t for t in targets if t.startswith(p)), n, col, mk)
        for p, n, col, mk in (
            ("egernia", "egernia", "C0", "o"),
            ("argus", "argus", "C2", "^"),
            ("dachs", "DaCHS", "C1", "s"),
        )
    ]
    fig, axes = plt.subplots(1, 3, figsize=(DBLW, 2.5), layout="constrained")
    for tg, name, col, mk in servers:
        kw = {"query_class": "mix", "response_format": "csv", "concurrency": 32}
        rps = [mean(s, "rps", target=tg, tier=t, **kw) for t in tiers]
        cores = [mean(r, "cpu_cores", target=tg, tier=t, **kw) for t in tiers]
        cpu = [1000 * mean(r, "cpu_seconds_per_request", target=tg, tier=t, **kw) for t in tiers]
        errors = [interval(s, "rps", target=tg, tier=t, **kw)[1] for t in tiers]
        axes[0].errorbar(
            tiers,
            rps,
            yerr=errors,
            capsize=2,
            marker=mk,
            color=col,
            label=f"{name} ($\\times${rps[-1] / rps[0]:.2f})",
        )
        axes[1].plot(tiers, cores, marker=mk, color=col, label=name)
        axes[2].plot(tiers, cpu, marker=mk, color=col, label=name)
    axes[1].plot(tiers, tiers, ls=":", color="0.5", lw=0.8, label="cores given")
    for ax, ylab, title in (
        (axes[0], "throughput (req s$^{-1}$)", "(a) mixed workload, $c=32$"),
        (axes[1], "CPU cores used", "(b) cores used of those given"),
        (axes[2], "CPU per request (ms)", "(c) cost per request"),
    ):
        ax.set_xticks(tiers)
        ax.set_xticklabels([str(t) for t in tiers])
        ax.set_yscale("log")
        ax.set_xlabel("tier (CPUs = GiB)")
        ax.set_ylabel(ylab)
        ax.set_title(title)
        ax.legend(frameon=False, loc="best")
    fig.savefig(out / "fig_threeway_scaling.pdf")
    plt.close(fig)


def fig_replicas(path, out: Path):
    """egernia's own configurations at one budget: standbys against more workers."""
    s, _r = load_csvs(path)
    cs = sorted({int(x["concurrency"]) for x in s})
    cfg = [
        ("24b", "one database, 4 workers", "C0", "o"),
        ("24r", "three standbys, 8 workers", "C3", "^"),
        ("24w", "one database, 8 workers", "C4", "s"),
    ]
    fig, axes = plt.subplots(1, 2, figsize=(DBLW, 2.5), layout="constrained", width_ratios=(1, 1.2))
    for tier, name, col, mk in cfg:
        ys = [
            mean(
                s,
                "rps",
                target="egernia-local",
                tier=tier,
                query_class="mix",
                response_format="csv",
                concurrency=c,
            )
            for c in cs
        ]
        errors = [
            interval(
                s,
                "rps",
                target="egernia-local",
                tier=tier,
                query_class="mix",
                response_format="csv",
                concurrency=c,
            )[1]
            for c in cs
        ]
        axes[0].errorbar(cs, ys, yerr=errors, capsize=2, marker=mk, color=col, label=name)
    axes[0].set_xscale("log", base=2)
    axes[0].set_xticks(cs)
    axes[0].set_xticklabels([str(c) for c in cs])
    axes[0].set_xlabel("concurrent clients")
    axes[0].set_ylabel("mixed workload (req s$^{-1}$)")
    axes[0].set_ylim(0, None)
    axes[0].legend(frameon=False, loc="lower right")
    axes[0].set_title("(a) the three configurations")
    classes = [c for c in CLASSES if any(x["query_class"] == c for x in s)]
    base = [
        mean(
            s,
            "rps",
            target="egernia-local",
            tier="24b",
            query_class=c,
            response_format="csv",
            concurrency=64,
        )
        for c in classes
    ]
    rep = [
        mean(
            s,
            "rps",
            target="egernia-local",
            tier="24r",
            query_class=c,
            response_format="csv",
            concurrency=64,
        )
        for c in classes
    ]
    ratio = [
        x / b
        if all(
            row["generator_guard_ok"] == "True"
            for row in s
            if row["tier"] in ("24b", "24r")
            and row["query_class"] == cls
            and row["response_format"] == "csv"
            and row["concurrency"] == "64"
        )
        else float("nan")
        for cls, x, b in zip(classes, rep, base)  # noqa: B905  (runs on Python 3.9 too)
    ]
    axes[1].bar(
        range(len(classes)), ratio, color=["C3" if v >= 1 else "0.6" for v in ratio], width=0.6
    )
    wmix = mean(
        s,
        "rps",
        target="egernia-local",
        tier="24w",
        query_class="mix",
        response_format="csv",
        concurrency=64,
    )
    axes[1].plot(
        [len(classes) - 1],
        [wmix / base[-1]],
        marker="s",
        ms=7,
        color="C4",
        mec="k",
        mew=0.6,
        ls="none",
        zorder=5,
        label="mix, 8 workers and one database (control)",
    )
    for i, value in enumerate(ratio):
        if math.isnan(value):
            axes[1].text(i, 0.12, "void", rotation=90, ha="center", fontsize=7)
    axes[1].axhline(1.0, color="0.3", lw=0.8)
    axes[1].set_xticks(range(len(classes)))
    axes[1].set_xticklabels(classes, rotation=45, ha="right")
    axes[1].set_ylabel("throughput relative to one database")
    axes[1].set_ylim(0, 2.05)
    axes[1].set_title("(b) what three standbys change, $c=64$")
    axes[1].legend(frameon=False, loc="upper left", fontsize=6)
    fig.savefig(out / "fig_replicas.pdf")
    plt.close(fig)


# ----------------------------------------------------------------- self-check
def _synthetic(d: Path):
    hdr_s = ",".join(
        [
            "target",
            "server",
            "query_class",
            "response_format",
            "concurrency",
            "repetition",
            "requests",
            "error_fraction",
            "rps",
            "latency_p50_s",
            "latency_p95_s",
            "ttfb_p95_s",
            "mean_response_bytes",
            "generator_cpu_peak",
            "generator_guard_ok",
            "tier",
        ]
    )
    hdr_r = ",".join(
        [
            "target",
            "tier",
            "query_class",
            "response_format",
            "concurrency",
            "repetition",
            "requests",
            "rps",
            "window_seconds",
            "coverage",
            "cpu_seconds",
            "cpu_cores",
            "cpu_seconds_per_request",
            "mem_mean_bytes",
            "mem_peak_bytes",
            "api_workers",
        ]
    )
    sc, rp = d / "scaling", d / "replicas"
    for p in (sc, rp):
        p.mkdir()
    rows_s, rows_r = [hdr_s], [hdr_r]
    for tg in ("egernia-scaling3", "argus-scaling3", "dachs-scaling3"):
        for t in (8, 16, 24):
            rows_s.append(f"{tg},x,mix,csv,32,1,100,0.0,{10 * t},0.1,0.2,0.1,1000,0.3,True,{t}")
            rows_r.append(f"{tg},{t},mix,csv,32,1,100,{10 * t},60,0.9,60,{t / 2},0.01,1e9,1e9,4")
    rows_s = [rows_s[0]] + [
        line.replace(",32,1,", f",32,{rep},") for line in rows_s[1:] for rep in (1, 2, 3)
    ]
    (sc / "summary.csv").write_text("\n".join(rows_s) + "\n")
    (sc / "resources.csv").write_text("\n".join(rows_r) + "\n")
    rows_s, rows_r = [hdr_s], [hdr_r]
    for tier in ("24b", "24r", "24w"):
        for cls in ("Q01", "Q11", "mix"):
            for c in (8, 32, 64):
                rows_s.append(
                    f"egernia-local,egernia,{cls},csv,{c},1,100,0.0,{c * 5},"
                    f"0.1,0.2,0.1,1000,0.3,True,{tier}"
                )
                rows_r.append(
                    f"egernia-local,{tier},{cls},csv,{c},1,100,{c * 5},60,0.9,60,4,0.01,1e9,1e9,4"
                )
    rows_s = [rows_s[0]] + [
        line.replace(",1,100,", f",{rep},100,") for line in rows_s[1:] for rep in (1, 2, 3)
    ]
    (rp / "summary.csv").write_text("\n".join(rows_s) + "\n")
    (rp / "resources.csv").write_text("\n".join(rows_r) + "\n")
    return sc, rp


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for name in ("run-ab", "replicas"):
        ap.add_argument(f"--{name}")
    for name in ("run-a", "run-b", "scaling"):
        ap.add_argument(f"--{name}", nargs="+")
    ap.add_argument("--out", default="figures", help="directory the figures are written to")
    ap.add_argument("--tables", default="tables", help="directory the tables are written to")
    a = ap.parse_args()
    if not any((a.run_ab, a.run_a, a.run_b, a.scaling, a.replicas)):
        with tempfile.TemporaryDirectory() as d:
            sc, rp = _synthetic(Path(d))
            fig_scaling(sc, Path(d))
            fig_replicas(rp, Path(d))

            def rung(target, rps, guard="True"):
                return [
                    {
                        "target": target,
                        "rps": str(rps + i),
                        "error_fraction": "0.0",
                        "generator_guard_ok": guard,
                    }
                    for i in range(3)
                ]

            assert verdict(rung("egernia-x", 100) + rung("argus-x", 50)) == "egernia"
            assert (
                verdict(rung("egernia-x", 100) + rung("argus-x", 95)) == "tie"
            )  # under ten percent
            assert verdict(rung("egernia-x", 100) + rung("argus-x", 50, "False")) == "void"
            failing = [dict(x, error_fraction="0.5") for x in rung("argus-x", 500)]
            assert verdict(rung("egernia-x", 100) + failing) == "egernia"  # sole clean server
            assert verdict(failing) == "void"  # no clean server
            assert (Path(d) / "fig_threeway_scaling.pdf").stat().st_size > 1000
            assert (Path(d) / "fig_replicas.pdf").stat().st_size > 1000
        print("self-check ok (no run directories given; nothing written)")
        raise SystemExit
    for d in (a.tables, a.out):
        Path(d).mkdir(parents=True, exist_ok=True)
    if a.run_ab:
        cells, servers = read_report(a.run_ab, name=lambda target: target.split("-")[-1])
        t = table(
            cells,
            ["skycell", "pgsphere"],
            32,
            Path(a.run_ab).name,
            Path(a.tables, "backend-ab.tex"),
        )
        print(f"backend-ab: {t} over {len(cells)} cells")
    for run, name in ((a.run_a, "final-a"), (a.run_b, "final-b")):
        if run:
            cells, servers = read_reports(run)
            t = table(
                cells,
                servers,
                32,
                " and ".join(Path(r).name for r in run),
                Path(a.tables, f"{name}.tex"),
            )
            print(f"{name}: {t} over {len(cells)} cells")
    if a.scaling:
        fig_scaling(a.scaling, Path(a.out))
        print("fig_threeway_scaling.pdf")
    if a.replicas:
        fig_replicas(a.replicas, Path(a.out))
        print("fig_replicas.pdf")
