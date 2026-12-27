"""At-a-glance views for REPORT.md: one summary row per engine, latency-vs-load charts, race results.
Derived only from fields already in each run's metrics.json and manifest.json. Imports nothing from report.py."""
import math, statistics as st

SUT = ("app", "worker", "db", "cache")

def med(xs):
    v = [x for x in xs if x is not None]
    return st.median(v) if v else None

def missed(stage, slo, min_n):
    """Why a load step missed the SLO, mirroring report.passes()."""
    a = stage["aggregate"]; out = []
    if a["p95"] is None: return ["no requests"]
    for q in ("p95", "p99"):
        if a["n"] >= min_n[q] and a[q] > slo[q + "_ms"]: out.append(q)
    if a["true_fail_pct"] >= slo["true_fail_pct"]: out.append("failures")
    if a["dropped_pct"] >= slo["dropped_pct"]: out.append("drops")
    return out

def cpu_ms(stage):
    """CPU milliseconds used by app, worker, database and cache, per request answered in that step."""
    res = stage.get("resources") or {}
    cpu = sum(res[r]["cpu_avg"] for r in SUT if r in res)          # % of one core
    rps = (stage.get("aggregate_all") or stage["aggregate"]).get("rps")
    return 10 * cpu / rps if cpu and rps else None

def mem_mb(stage):
    return (stage.get("resources") or {}).get("sut_total_rss_peak_mb")

def engine_row(key, ms, slo, min_n):
    engine, tier, mode, ladder, buckets = key
    knees = [m["knee_step"] for m in ms]
    k = None if any(x is None for x in knees) else min(knees)     # same conservative knee as Table A
    at = [m["stages"][k] for m in ms] if k is not None else []
    top = k is not None and k == len(ladder) - 1
    if top: why = "untried above"
    else:
        nxt = 0 if k is None else k + 1
        reasons = next((r for r in (missed(m["stages"][nxt], slo, min_n) for m in ms) if r), [])
        why = (", ".join(reasons) or "not recorded") + f" at {ladder[nxt]:g}"
    steps = []
    for i, rate in enumerate(ladder):
        ss = [m["stages"][i] for m in ms]
        steps.append({"offered": rate, "passed": all(s["passes_slo"] for s in ss),
                      **{f: med([s["aggregate"].get(f) for s in ss]) for f in ("ok_rps", "p50", "p95", "p99", "true_fail_pct", "dropped_pct", "shed_pct")},
                      "cpu_ms": med([cpu_ms(s) for s in ss]), "mem_mb": med([mem_mb(s) for s in ss])})
    held = steps[k] if k is not None else {}
    return {"engine": engine, "tier": tier, "mode": mode, "buckets": buckets, "trials": len(ms), "ladder": list(ladder),
            "held_rps": ladder[k] if k is not None else None, "lower_bound": top, "why": why,
            **{f: held.get(f) for f in ("p95", "p99", "shed_pct", "mem_mb", "cpu_ms")}, "steps": steps}

def race_row(run, cfg):
    """One valid race run. cfg is the 'races' block of that run's manifest."""
    r = run.get("races") or {}; inv = run.get("invariants") or {}
    def cell(race, verb, limit=None):
        """Answered successes, with the attempts that got no usable answer beside them: a low count with
        many unanswered attempts does not show that the rule held."""
        if race not in cfg: return None
        won = r.get(f"{race}:won", 0)
        none = sum(r.get(f"{race}:{k}", 0) for k in ("engine_error", "adapter_error", "prep_failed", "script_error"))
        n = f"**{won}**" if limit is not None and won > limit else str(won)
        return f"{n} {verb}" + (f", {none} unanswered" if none else "")
    stock = (cfg.get("last_units") or {}).get("stock")
    flag = lambda k: "—" if inv.get(k) is None else (f"**{inv[k]}**" if inv[k] else "0")
    return {"engine": run["engine"], "tier": run["tier"], "run": run["run"],
            "cells": [cell("last_units", f"won of {stock} in stock", stock), cell("single_use_coupon", "used it", 1),
                      flag("oversold_units"), flag("negative_stock_rows"), flag("ledger_mismatch_rows"), flag("coupon_overburns"),
                      flag("duplicate_orders_per_cart"), flag("duplicate_captures")]}

def build(funnels, races, slo, min_n):
    """funnels: {(engine, tier, mode, ladder, buckets): [metrics]}. races: [(metrics, race config)]."""
    return {"slo": slo, "engines": [engine_row(k, v, slo, min_n) for k, v in sorted(funnels.items())],
            "races": [race_row(m, cfg) for m, cfg in sorted(races, key=lambda x: (x[0]["engine"], x[0]["run"]))]}

def num(v, nd=0):
    return "—" if v is None else f"{v:.{nd}f}"

def name(row):
    extra = "" if row["buckets"] == "all" else f", {row['buckets']} only"
    return f"{row['engine']} ({row['tier']}{extra})"

def chart_file(row):
    steps = "-".join(f"{x:g}" for x in row["ladder"])
    return f"load_{row['engine']}_{row['tier']}_{row['mode']}_{row['buckets']}_{steps}.svg".replace(",", "+")

W, H, L, R, TOP, BOT = 300, 210, 44, 12, 30, 40

def chart(row, slo, xmin, xmax, ymin, ymax):
    """p95 against offered load for one engine. Both axes logarithmic; every chart of a report shares both scales."""
    X = lambda v: L + (W - L - R) * math.log(v / xmin) / math.log(xmax / xmin)
    Y = lambda v: TOP + (H - TOP - BOT) * (math.log10(ymax) - math.log10(max(v, ymin))) / (math.log10(ymax) - math.log10(ymin))
    t = lambda x, y, s, extra="": f'<text x="{x:.0f}" y="{y:.0f}" {extra}>{s}</text>'
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="sans-serif" font-size="11" fill="#1f2328">',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>', t(8, 17, f"{name(row)} · {row['mode']}", 'font-size="12" font-weight="bold"')]
    d = 10 ** math.floor(math.log10(ymin))
    while d <= ymax:
        if d >= ymin:
            o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(d):.1f}" y2="{Y(d):.1f}" stroke="#d0d7de"/>')
            o.append(t(L - 5, Y(d) + 4, f"{d:g}", 'text-anchor="end"'))
        d *= 10
    y = Y(slo["p95_ms"])
    o.append(f'<line x1="{L}" x2="{W - R}" y1="{y:.1f}" y2="{y:.1f}" stroke="#cf222e" stroke-dasharray="4 3"/>')
    o.append(t(L + 3, y - 3, f"p95 limit {slo['p95_ms']} ms", 'fill="#cf222e" font-size="10"'))
    pts = [s for s in row["steps"] if s["p95"] is not None]
    o.append('<polyline fill="none" stroke="#0969da" stroke-width="2" points="' + " ".join(f"{X(s['offered']):.1f},{Y(s['p95']):.1f}" for s in pts) + '"/>')
    for s in pts:
        fill = "#0969da" if s["passed"] else "#ffffff"
        o.append(f'<circle cx="{X(s["offered"]):.1f}" cy="{Y(s["p95"]):.1f}" r="4" fill="{fill}" stroke="#0969da" stroke-width="2">'
                 f'<title>{s["offered"]:g} req/s: p95 {s["p95"]:.0f} ms</title></circle>')
    v = xmin
    while v <= xmax:
        o.append(t(X(v), H - BOT + 15, f"{v:g}", f'text-anchor="{"end" if v == xmax else "middle"}"'))
        v *= 2
    o.append(t(8, H - 8, "p95 ms vs offered req/s (log) · hollow = missed SLO", 'font-size="10" fill="#59636e"'))
    return "\n".join(o) + "\n</svg>\n"

def charts(G):
    """{file name: svg} for every engine row."""
    steps = [s for r in G["engines"] for s in r["steps"] if s["p95"] is not None]
    if not steps: return {}
    lim = G["slo"]["p95_ms"]
    xmin = 2 ** math.floor(math.log2(min(s["offered"] for s in steps)))
    xmax = max(2 ** math.ceil(math.log2(max(s["offered"] for s in steps))), xmin * 2)
    ymin = 10 ** math.floor(math.log10(max(min(s["p95"] for s in steps), 1)))
    ymax = 10 ** math.ceil(math.log10(max(max(s["p95"] for s in steps), lim * 2)))
    return {chart_file(r): chart(r, G["slo"], xmin, xmax, ymin, ymax) for r in G["engines"]}

def table(L, head, rows):
    L += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows] + [""]

def markdown(G):
    E = G["engines"]; slo = G["slo"]
    L = ["## At a glance", ""]
    if not E: L += ["No valid load runs.", ""]
    for mode in sorted({r["mode"] for r in E}):
        L += [f"### Load: {mode} mode", ""]
        rows = [r for r in E if r["mode"] == mode]
        table(L, ["Engine (tier)", "Held req/s", "Stopped by", "p95 ms", "p99 ms", "Shed %", "CPU ms / request", "Peak memory MB", "Trials"],
              [[name(r), "none" if r["held_rps"] is None else ("≥ " if r["lower_bound"] else "") + f"{r['held_rps']:g}", r["why"],
                num(r["p95"]), num(r["p99"]), num(r["shed_pct"], 1), num(r["cpu_ms"], 1), num(r["mem_mb"]), r["trials"]] for r in rows])
    if E:
        L += [f"**Held** is the highest offered load where this and every lower step met the SLO (p95 ≤ {slo['p95_ms']} ms, p99 ≤ {slo['p99_ms']} ms, "
              f"failed < {slo['true_fail_pct']}%, dropped < {slo['dropped_pct']}%). **≥** means the run never tried a higher step, so the limit is unknown. "
              "Engines were tried on different steps: compare the curves, not only this column. CPU and memory cover app, worker, database and cache at the held step. "
              "At low load, background CPU weighs heavily in the per-request figure. Engines are listed alphabetically.", "", "### p95 latency as load rises", "",
              " ".join(f"![{name(r)} {r['mode']}: p95 against offered load]({chart_file(r)})" for r in sorted(E, key=lambda r: (r["mode"], r["engine"]))), "",
              "<details><summary>Every load step, in numbers</summary>", ""]
        table(L, ["Engine (tier)", "Mode", "Offered req/s", "OK req/s", "p50", "p95", "p99", "Failed %", "Dropped %", "Shed %", "CPU ms / request", "Peak memory MB", "SLO"],
              [[name(r), r["mode"], f"{s['offered']:g}", num(s["ok_rps"], 1), num(s["p50"]), num(s["p95"]), num(s["p99"]), num(s["true_fail_pct"], 1),
                num(s["dropped_pct"], 1), num(s["shed_pct"], 1), num(s["cpu_ms"], 1), num(s["mem_mb"]), "met" if s["passed"] else "missed"] for r in E for s in r["steps"]])
        L += ["</details>", ""]
    if G["races"]:
        L += ["### Races: what got through", "",
              "One row per valid race run. **Bold** is a broken rule. An unanswered attempt is one that ended in an error or timeout, "
              "so a zero beside many of them does not show that the rule holds.", ""]
        table(L, ["Engine (tier)", "Last-units buyers", "Single-use coupon", "Oversold units", "Negative stock rows", "Ledger mismatches",
                  "Coupon over-burns", "Carts ordered twice", "Duplicate captures"],
              [[f"{r['engine']} ({r['tier']})", *[c or "—" for c in r["cells"]]] for r in G["races"]])
    return L
