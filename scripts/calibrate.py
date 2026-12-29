#!/usr/bin/env python3
"""calibrate.py RUN_DIR [RUN_DIR ...] ENGINE  — writes engines/ENGINE/calibration.json (requests per iteration, per bucket)
from one or more probe runs, so each bucket's arrival rate yields the spec's request share for that adapter. With several
runs the counts are pooled (requests over iterations, summed), so a bucket with few journeys per probe (admin) is measured
on all of them. Committed with the adapter; shown in Table E."""
import csv, json, os, sys

def refusal(run):
    """Why this probe cannot calibrate anything, or None: the engine was not answering, or the SUT was OOM-killed before
    the end of the steps it would be measured on (an OOM kill further up the ladder is ordinary overload)."""
    m = json.load(open(os.path.join(run, "metrics.json")))
    st = m.get("stages") or []
    if not st: return None
    basis = [s for s in st if s.get("passes_slo")] or st[:1]
    ok = basis[0]["aggregate"]["ok_pct"]
    if ok < 50: return f"only {ok}% of requests succeeded on its lightest measured step: the engine was not answering"
    p = os.path.join(run, "stats.csv")
    if os.path.exists(p):
        first, end = {}, basis[-1]["end"]
        for r in csv.DictReader(open(p)):
            if r["role"] in ("loadgen", "gateway") or float(r["ts"]) > end: continue
            n = int(r["oom_kill"] or 0)
            if n > first.setdefault((r["role"], r["unit"]), n): return f"the {r['role']} was OOM-killed before the measured steps ended"
    return None

*runs, engine = sys.argv[1:]
for r in runs:
    why = refusal(r)
    if why: sys.exit(f"cannot calibrate from {os.path.basename(r)}: {why}")
ms = [json.load(open(os.path.join(r, "metrics.json"))) for r in runs]
# Only probes measured on steps the engine held calibrate: a probe that held no step was measured under overload, where
# journeys abort early, and pooling counts by iterations would let it outweigh every held probe (an overloaded probe
# runs thousands of iterations on its upper steps, a held step a few dozen), so the calibration never moved. With no
# held probe at all, the latest probe alone is used.
held = [m for m in ms if m.get("req_per_iter_basis", "held") == "held"]
ms = held or ms[-1:]
for m in ms:
    if m.get("req_unsized_kinds"): print(f"warning: {m['run']}: no finished journey to size {', '.join(m['req_unsized_kinds'])}", file=sys.stderr)
cal = {}
for b in {b for m in ms for b in m["req_per_iter"]}:
    pooled = [m["req_iter_counts"][b] for m in ms if b in (m.get("req_iter_counts") or {})]
    if len(pooled) == len([m for m in ms if b in m["req_per_iter"]]) and sum(i for _, i in pooled):
        cal[b] = round(sum(r for r, _ in pooled) / sum(i for _, i in pooled), 3)
    else:   # runs from before the counts were recorded: the latest run's ratio
        cal[b] = [m["req_per_iter"][b] for m in ms if b in m["req_per_iter"]][-1]
journeys = {b: sum(m["req_iter_counts"][b][1] for m in ms if b in (m.get("req_iter_counts") or {})) for b in cal}
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engines", engine, "calibration.json")
json.dump({**cal, "_journeys": journeys, "_from_run": "+".join(m["run"] for m in ms), "_basis": "held" if held else "overload (no probe held a step)"}, open(p, "w"), indent=1)
print(open(p).read())
