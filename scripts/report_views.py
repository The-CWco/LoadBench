"""At-a-glance views for REPORT.md: one summary row per engine, latency-vs-load charts, race results.
Derived only from fields already in each run's metrics.json and manifest.json. Imports nothing from report.py."""
import html, math, re, statistics as st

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

def esc(v):
    """Engine, mode and bucket names come from a run's manifest: keep them inert in SVG, HTML and table cells."""
    return html.escape(str(v)).replace("|", "&#124;").replace("[", "&#91;").replace("]", "&#93;")

def engine_row(key, ms, slo, min_n):
    engine, tier, mode, ladder, buckets = key
    knees = [m["knee_step"] for m in ms]
    k = None if any(x is None for x in knees) else min(knees)     # same conservative knee as Table A
    at = [m["stages"][k] for m in ms] if k is not None else []
    top = k is not None and k == len(ladder) - 1
    if top: why = "untried above"
    else:
        nxt = 0 if k is None else k + 1
        reasons = list(dict.fromkeys(x for m in ms for x in missed(m["stages"][nxt], slo, min_n)))   # every trial's, once
        why = (", ".join(reasons) or "not recorded") + f" at {ladder[nxt]:g}"
    steps = []
    for i, rate in enumerate(ladder):
        ss = [m["stages"][i] for m in ms]
        steps.append({"offered": rate, "passed": all(s["passes_slo"] for s in ss),
                      **{q + "_judged": all(s["aggregate"]["n"] >= min_n[q] for s in ss) for q in ("p95", "p99")},
                      **{f: med([s["aggregate"].get(f) for s in ss]) for f in ("ok_rps", "p50", "p95", "p99", "true_fail_pct", "dropped_pct", "shed_pct")},
                      "cpu_ms": med([cpu_ms(s) for s in ss]), "mem_mb": med([mem_mb(s) for s in ss])})
    held = steps[k] if k is not None else {}
    return {"engine": engine, "tier": tier, "mode": mode, "buckets": buckets, "trials": len(ms), "ladder": list(ladder),
            "held_rps": ladder[k] if k is not None else None, "lower_bound": top, "why": why, "slo": slo,
            **{f: held.get(f) for f in ("p95", "p99", "p95_judged", "p99_judged", "shed_pct", "mem_mb", "cpu_ms")}, "steps": steps}

def race_row(run, cfg):
    """One valid race run. cfg is the 'races' block of that run's manifest."""
    r = run.get("races") or {}; inv = run.get("invariants") or {}
    def cell(race, verb, key="won", limit=None):
        """Successes, then what else happened: a low count beside many errors does not show that the rule held."""
        if race not in cfg: return None
        got = r.get(f"{race}:{key}", 0)
        errors = r.get(f"{race}:engine_error", 0)
        unraced = sum(r.get(f"{race}:{k}", 0) for k in ("adapter_error", "prep_failed", "script_error"))
        n = f"**{got}**" if limit is not None and got > limit else str(got)
        return f"{n} {verb}" + (f", {errors} errors or timeouts" if errors else "") + (f", {unraced} never raced" if unraced else "")
    stock = (cfg.get("last_units") or {}).get("stock")
    flag = lambda k: "—" if inv.get(k) is None else (f"**{inv[k]}**" if inv[k] else "0")
    secs = run.get("race_seconds") or {}
    return {"engine": run["engine"], "tier": run["tier"], "run": run["run"],
            "seconds": [f"{secs[k][0]:g} / {secs[k][1]:g}" if k in secs else None for k in ("last_units", "single_use_coupon", "double_submit", "restock_vs_buy")],
            "outcomes": [cell("last_units", f"won of {stock} in stock", limit=stock), cell("single_use_coupon", "used it", limit=1),
                         cell("double_submit", "accepted"), cell("double_capture", "done", key="done"), cell("restock_vs_buy", "won")],
            "broken": [flag(k) for k in ("oversold_units", "negative_stock_rows", "ledger_mismatch_rows", "coupon_overburns",
                                         "duplicate_orders_per_cart", "duplicate_captures")]}

def build(funnels, races, slos, min_n):
    """funnels: {(engine, tier, mode, ladder, buckets): [metrics]}. races: [(metrics, race config)].
    slos: {run name: the SLO that run was judged against}. Trials judged against different limits get their own rows."""
    rows = []
    for key, ms in sorted(funnels.items()):
        by = {}
        for m in ms: by.setdefault(tuple(sorted(slos[m["run"]].items())), []).append(m)
        rows += [engine_row(key, group, dict(slo), min_n) for slo, group in sorted(by.items())]
    return {"min_n": min_n, "engines": rows,
            "races": [race_row(m, cfg) for m, cfg in sorted(races, key=lambda x: (x[0]["engine"], x[0]["run"]))]}

def write_row(key, ms, slo, min_n):
    """One engine's write-only runs on one ladder. Held step: the highest every trial held, as in the other tables."""
    suite, engine, tier, mode, ladder = key
    knees = [m["knee_step"] for m in ms]; k = None if any(x is None for x in knees) else min(knees)
    steps = []
    for i, rate in enumerate(ladder):
        ss = [m["stages"][i] for m in ms]; ws = [s["writes"] for s in ss]
        why = list(dict.fromkeys(x for s in ss for x in missed(s, slo, min_n) + ([] if s["writes"]["orders_kept_up"] else ["orders fell behind"])))
        dls = [w["deadlocks_db"] for w in ws if w["deadlocks_db"] is not None]
        steps.append({"shoppers": rate, "held": all(s["passes_slo"] for s in ss), "why": why,
                      **{f: med([w[f] for w in ws]) for f in ("orders_offered_rps", "orders_paid_rps", "write_rps", "write_share_pct")},
                      **{q: med([s["aggregate"][q] for s in ss]) for q in ("p50", "p95", "p99", "true_fail_pct", "dropped_pct", "shed_pct", "unexpected_4xx_pct")},
                      **{q + "_judged": all(s["aggregate"]["n"] >= min_n[q] for s in ss) for q in ("p95", "p99")},
                      # deadlocks are added up over trials: one is a finding, and a median would hide it
                      "deadlocks_db": sum(dls) if dls else None, "deadlock_answers": sum(w["deadlock_answers"] for w in ws),
                      "orders_failed": sum(w["order_results"].get("failed", 0) for w in ws), "orders_refused": sum(w["order_results"].get("refused", 0) for w in ws),
                      "no_stock": sum(w["order_results"].get("no_stock", 0) for w in ws), "orders": sum(sum(w["order_results"].values()) for w in ws),
                      "cpu_ms": med([cpu_ms(s) for s in ss]), "mem_mb": med([mem_mb(s) for s in ss])})
    top = k is not None and k == len(ladder) - 1
    nxt = None if top else steps[0 if k is None else k + 1]
    tables = {}
    for m in ms:
        for t, n in (m.get("deadlock_tables") or {}).items(): tables[t] = tables.get(t, 0) + n
    broken = {r: max((m.get("invariants") or {}).get(r) or 0 for m in ms) for r in
              ("oversold_units", "negative_stock_rows", "ledger_mismatch_rows", "coupon_overburns", "duplicate_orders_per_cart", "duplicate_captures", "orphan_reservations")}
    first = next((s for s in steps if s["deadlocks_db"] or s["deadlock_answers"]), None)
    return {"suite": suite, "engine": engine, "tier": tier, "mode": mode, "buckets": "all", "trials": len(ms), "ladder": list(ladder), "slo": slo, "steps": steps,
            "held": steps[k] if k is not None else None, "lower_bound": top,
            "why": "not reached" if top else (", ".join(nxt["why"]) or "not recorded") + f" at {nxt['shoppers']:g}",
            "peak_orders_rps": max((s["orders_paid_rps"] or 0 for s in steps), default=None), "peak_write_rps": max((s["write_rps"] or 0 for s in steps), default=None),
            "deadlocks_db": sum(s["deadlocks_db"] for s in steps if s["deadlocks_db"] is not None) if any(s["deadlocks_db"] is not None for s in steps) else None,
            "deadlock_answers": sum(s["deadlock_answers"] for s in steps), "orders": sum(s["orders"] for s in steps),
            "deadlocks_from": first["shoppers"] if first else None, "deadlock_tables": tables, "broken": {r: n for r, n in broken.items() if n}}

def build_writes(groups, slos, min_n):
    return [write_row(key, ms, slos[ms[0]["run"]], min_n) for key, ms in sorted(groups.items())]

def writes_markdown(rows, cfg):
    if not rows: return []
    W = cfg.get("writes") or {}; L = ["## Write-only load", "",
        f"No browsing and no logins: guests fill carts and order, at a rate that climbs until the engine no longer keeps up. Each cart holds {W['lines'][0]} to {W['lines'][1]} different "
        f"products in random order, {100 * W['hot_share']:.0f}% of them from the {W['hot_products']} best sellers; shopper number n has the same cart on every engine.", ""]
    title = {"orders": "### Orders only: every shopper places and pays an order",
             "writes": f"### Carts and orders: {100 * W['cart_share']:.0f}% of shoppers only edit a cart, {100 - 100 * W['cart_share']:.0f}% order"}
    for suite in ("orders", "writes"):
        rs = [r for r in rows if r["suite"] == suite]
        if not rs: continue
        h = lambda r, f, nd: "none" if r["held"] is None else ("≥ " if r["lower_bound"] else "") + num(r["held"][f], nd)
        L += [title[suite], ""]
        table(L, ["Engine (tier)", "Held shoppers/s", "Held orders/s", "Held write requests/s", "p95 ms there", "p99 ms there", "Limit reached because", "Most orders/s at any step", "Most write requests/s", "Peak memory MB", "Trials"],
              [[name(r), h(r, "shoppers", 2), h(r, "orders_paid_rps", 2), h(r, "write_rps", 1), pctl(r["held"] or {}, "p95"), pctl(r["held"] or {}, "p99"), r["why"],
                num(r["peak_orders_rps"], 2), num(r["peak_write_rps"], 1), num(med([max((s["mem_mb"] or 0) for s in r["steps"])])), r["trials"]] for r in rs])
        L += ["Deadlocks and broken rules in the same runs, all steps and trials together:", ""]
        table(L, ["Engine (tier)", "Deadlocks in the database", "Per 1,000 orders tried", "From shoppers/s", "Answers to shoppers naming a deadlock", "Tables named in the database's log", "Orders refused: no stock", "Rules broken"],
              [[name(r), num(r["deadlocks_db"]), num(1000 * r["deadlocks_db"] / r["orders"], 2) if r["deadlocks_db"] is not None and r["orders"] else "—",
                "never" if r["deadlocks_from"] is None else f"{r['deadlocks_from']:g}", r["deadlock_answers"], esc(", ".join(list(r["deadlock_tables"])[:3])) or "—",
                sum(s["no_stock"] for s in r["steps"]), esc(", ".join(f"{k.replace('_', ' ')}: {n}" for k, n in r["broken"].items())) or "none"] for r in rs])
        L += ["<details><summary>Every step</summary>", ""]
        table(L, ["Engine (tier)", "Shoppers/s", "Orders/s wanted", "Orders/s paid", "Write requests/s", "Writes among requests %", "p50", "p95", "p99", "Failed %", "Dropped %", "Shed %", "Unexpected 4xx %", "Orders failed", "Orders refused", "Deadlocks (database)", "CPU ms / request", "Held"],
              [[name(r), f"{s['shoppers']:g}", num(s["orders_offered_rps"], 2), num(s["orders_paid_rps"], 2), num(s["write_rps"], 1), num(s["write_share_pct"], 0), num(s["p50"]), pctl(s, "p95"), pctl(s, "p99"),
                num(s["true_fail_pct"], 1), num(s["dropped_pct"], 1), num(s["shed_pct"], 1), num(s["unexpected_4xx_pct"], 1), s["orders_failed"], s["orders_refused"], num(s["deadlocks_db"]), num(s["cpu_ms"], 1),
                "yes" if s["held"] else "no: " + ", ".join(s["why"])] for r in rs for s in r["steps"]])
        L += ["</details>", ""]
    L += [f"**Held**: the highest rate where this and every lower step met the limits ({limits(rows[0]['slo'])}) and at most 5% of the wanted orders went unpaid. \\* too few requests to judge. "
          "**≥**: the top step was held, so the limit lies higher. Orders/s compares engines directly; write requests/s does not, because engines split the same order into a different number of requests. "
          "A deadlock the engine retried shows only in the database's count. No deadlocks means none happened in this load; it is consistent with ordered locking but does not prove it. "
          "An order refused for stock counts neither as saturation nor as a deadlock. Payment webhooks come on top of the write requests counted here. Admin batches are not part of this load.", ""]
    return L

def num(v, nd=0):
    return "—" if v is None else f"{v:.{nd}f}"

def name(row):
    extra = "" if row["buckets"] == "all" else f", {row['buckets']} only"
    return esc(f"{row['engine']} ({row['tier']}{extra})")

def chart_file(row):
    steps = "-".join(f"{x:g}" for x in row["ladder"])
    limit = f"{row['slo']['p95_ms']:g}"
    stem = f"load_{row['engine']}_{row['tier']}_{row['mode']}_{row['buckets']}_{steps}_p95-{limit}".replace(",", "+")
    return re.sub(r"[^A-Za-z0-9_.+-]", "-", stem) + ".svg"

W, H, L, R, TOP, BOT = 300, 210, 44, 12, 30, 40

def chart(row, xmin, xmax, ymin, ymax):
    """p95 against offered load for one engine. Both axes logarithmic; every chart of a report shares both scales."""
    slo = row["slo"]
    X = lambda v: L + (W - L - R) * math.log(v / xmin) / math.log(xmax / xmin)
    Y = lambda v: TOP + (H - TOP - BOT) * (math.log10(ymax) - math.log10(max(v, ymin))) / (math.log10(ymax) - math.log10(ymin))
    t = lambda x, y, s, extra="": f'<text x="{x:.0f}" y="{y:.0f}" {extra}>{s}</text>'
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="sans-serif" font-size="11" fill="#1f2328">',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>', t(8, 17, f"{name(row)} · {esc(row['mode'])}", 'font-size="12" font-weight="bold"')]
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
    lim = max(r["slo"]["p95_ms"] for r in G["engines"])
    xmin = 2 ** math.floor(math.log2(min(s["offered"] for s in steps)))
    xmax = max(2 ** math.ceil(math.log2(max(s["offered"] for s in steps))), xmin * 2)
    ymin = 10 ** math.floor(math.log10(max(min(s["p95"] for s in steps), 1)))
    ymax = 10 ** math.ceil(math.log10(max(max(s["p95"] for s in steps), lim * 2)))
    return {chart_file(r): chart(r, xmin, xmax, ymin, ymax) for r in G["engines"]}

def table(L, head, rows):
    L += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows] + [""]

def pctl(row, q):
    """A percentile, starred when the step had too few requests for the SLO to judge it."""
    return num(row.get(q)) + ("" if row.get(q) is None or row.get(q + "_judged") else "*")

def limits(slo):
    return (f"p95 ≤ {slo['p95_ms']} ms, p99 ≤ {slo['p99_ms']} ms, failed < {slo['true_fail_pct']}%, "
            f"dropped < {slo['dropped_pct']}%")

def markdown(G):
    E = G["engines"]; min_n = G["min_n"]
    L = ["## At a glance", ""]
    if not E: L += ["No valid load runs.", ""]
    for mode in sorted({r["mode"] for r in E}):
        L += [f"### Load: {esc(mode)} mode", ""]
        rows = [r for r in E if r["mode"] == mode]
        table(L, ["Engine (tier)", "Held req/s", "Stopped by", "p95 ms", "p99 ms", "Shed %", "CPU ms / request", "Peak memory MB", "Trials"],
              [[name(r), "none" if r["held_rps"] is None else ("≥ " if r["lower_bound"] else "") + f"{r['held_rps']:g}", r["why"],
                pctl(r, "p95"), pctl(r, "p99"), num(r["shed_pct"], 1), num(r["cpu_ms"], 1), num(r["mem_mb"]), r["trials"]] for r in rows])
    if E:
        slos = {limits(r["slo"]) for r in E}
        slo_text = slos.pop() if len(slos) == 1 else "; ".join(sorted({f"{name(r)}: {limits(r['slo'])}" for r in E}))
        L += [f"**Held** is the highest offered load where this and every lower step met the SLO ({slo_text}). "
              f"\\* not judged: the SLO only checks p95 with at least {min_n['p95']} requests in the step and p99 with at least {min_n['p99']}. "
              "**≥** means the run never tried a higher step, so the limit is unknown. "
              "Engines were tried on different steps: compare the curves, not only this column. CPU and memory cover app, worker, database and cache at the held step. "
              "At low load, background CPU weighs heavily in the per-request figure. Engines are listed alphabetically.", "", "### p95 latency as load rises", "",
              " ".join(f"![{name(r)} {esc(r['mode'])}: p95 against offered load]({chart_file(r)})" for r in sorted(E, key=lambda r: (r["mode"], r["engine"]))), "",
              "<details><summary>Every load step, in numbers</summary>", ""]
        table(L, ["Engine (tier)", "Mode", "Offered req/s", "OK req/s", "p50", "p95", "p99", "Failed %", "Dropped %", "Shed %", "CPU ms / request", "Peak memory MB", "SLO"],
              [[name(r), esc(r["mode"]), f"{s['offered']:g}", num(s["ok_rps"], 1), num(s["p50"]), pctl(s, "p95"), pctl(s, "p99"), num(s["true_fail_pct"], 1),
                num(s["dropped_pct"], 1), num(s["shed_pct"], 1), num(s["cpu_ms"], 1), num(s["mem_mb"]), "met" if s["passed"] else "missed"] for r in E for s in r["steps"]])
        L += ["</details>", ""]
    if G["races"]:
        L += ["### Races: what happened", "",
              "One row per valid race run. **Bold** is over the limit. \"Never raced\" attempts failed in setup or in the adapter. "
              "A low count beside many errors does not show that the rule holds.", ""]
        table(L, ["Engine (tier)", "Last units", "Single-use coupon", "Double submit", "Double capture", "Restock vs buy"],
              [[esc(f"{r['engine']} ({r['tier']})"), *[c or "—" for c in r["outcomes"]]] for r in G["races"]])
        L += ["### Races: how long a racing checkout took (median / slowest, seconds)", ""]
        table(L, ["Engine (tier)", "Last units", "Single-use coupon", "Double submit", "Restock vs buy"],
              [[esc(f"{r['engine']} ({r['tier']})"), *[c or "—" for c in r["seconds"]]] for r in G["races"]])
        L += ["### Races: rules broken", ""]
        table(L, ["Engine (tier)", "Oversold units", "Negative stock rows", "Ledger mismatches", "Coupon over-burns", "Carts ordered twice", "Duplicate captures"],
              [[esc(f"{r['engine']} ({r['tier']})"), *r["broken"]] for r in G["races"]])
    return L
