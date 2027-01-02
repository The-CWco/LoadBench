#!/usr/bin/env python3
"""Plans and runs a full campaign in a balanced order, so warm caches, host drift and time of day hit every engine alike.
  drive.py plan  --engines saleor,medusa,... --tier a --mode knee [--trials 3]   -> prints the order
  drive.py probe ENGINE --tier a --mode knee      -> short ladder, writes engines/ENGINE/probe-<tier>-<mode>.json with the knee guess
  drive.py run   --engines ... --tier a --mode knee [--trials 3]   -> the whole benchmark, no hand steps:
                 prepare (dataset, image, seed, contract) -> probe -> calibrate -> calibrated probe -> trials -> races -> report
  drive.py writes --engines ... --tier c [--trials 3] [--suites orders,writes]   -> write-only load: prepare -> probe -> trials -> report
Order: trial t visits engines forward on odd t and backward on even t (ABBA), so each engine's mean position is the same."""
import argparse, json, os, subprocess, sys, yaml
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
CFG = yaml.safe_load(open(os.path.join(ROOT, "bench.yaml")))

def order(engines, trials):
    out = []
    for t in range(1, trials + 1):
        seq = engines if t % 2 else list(reversed(engines))
        out += [(e, t) for e in seq]
    return out

def sh(env, *args):
    print("+", " ".join(args), flush=True)
    return subprocess.call(list(args), env={**os.environ, **env}, cwd=ROOT)

def probe(e, tier, mode, rid=None, ladder=None, plateau=None):
    P = CFG["protocol"]; lad = ",".join(str(x) for x in (ladder or P["probe_ladder"]))
    rid = rid or f"probe-{e}-{tier}-{mode}"
    sh({"LADDER": lad, "PLATEAU_S": str(plateau or P["probe_plateau_s"]), "WARMUP_S": "30", "RUN_ID": rid, "RESULTS": os.path.join(ROOT, "results", "_probes")},
       "bash", "scripts/run.sh", e, tier, mode, "0", "funnel")
    return os.path.join(ROOT, "results", "_probes", rid)

def short_of_journeys(cal, rate):
    """Seconds one plateau at `rate` req/s needs to give every variable-length bucket its minimum journeys (0: all have it).
    A journey's length varies, so a ratio from a few dozen journeys can be far off (Cartwright: 3.59 from 39, against 4.4)."""
    need = 0
    for b in ("browse", "cart", "checkout", "auth"):
        short = CFG["protocol"]["calibration_min_journeys"] - cal.get("_journeys", {}).get(b, 0)
        if short > 0 and cal.get(b, 0) > 1.5:
            need = max(need, short * cal[b] / (CFG["mix"][b] * rate))
    return int(need * 1.1) + 1 if need else 0

def size_calibration(e, tier, mode, done, rate):
    """Pools the probes, then adds long plateaus at a rate the engine holds until every bucket has enough journeys."""
    path = os.path.join(ROOT, "engines", e, "calibration.json")
    for i in range(4):
        if sh({}, "python3", "scripts/calibrate.py", *done, e): sys.exit(f"calibration failed for {e}")
        need = short_of_journeys(json.load(open(path)), rate)
        if not need: return
        if i == 3: break
        d = probe(e, tier, mode, f"probe-{e}-{tier}-{mode}-size{i}", ladder=[rate],
                  plateau=max(CFG["protocol"]["probe_plateau_s"], min(need, 1800)))   # never shorter than the ramp
        m = json.load(open(os.path.join(d, "metrics.json")))
        bad = [r for r in m.get("invalid_reasons") or [] if not r.startswith(("calibration drift", "realized mix off"))]
        if bad: sys.exit(f"sizing probe for {e} is invalid: {bad} ({d})")
        done.append(d)
    sys.exit(f"calibration for {e} still has too few journeys: {json.load(open(path))['_journeys']}")

def calibrated_ladder(e, tier, mode):
    """Probe once to measure requests per iteration, write calibration.json, probe again with it (repeating while it drifts), and take the measured
    ladder from the calibrated probe. Stops if the calibrated probe is invalid (the harness, not the engine, failed)."""
    d1 = probe(e, tier, mode, f"probe-{e}-{tier}-{mode}-uncal")
    # A stateful journey's requests per iteration depend on how far each virtual user gets through its session (a first
    # step can cost more than a later one), and that depends on the offered rates, which the calibration sets. So the
    # calibration is a fixed point: if the calibrated probe drifts from it, calibrate again from that probe (at most twice).
    # The same holds for a bucket with few journeys per probe (admin: a handful of operations, 1 to 20 requests each), whose
    # measured size is noisy: so a calibrated probe that fails the mix gate or drifts is calibrated again from all the
    # probes so far, pooled. A probe that fails for any other reason stops the run.
    done = [d1]
    for attempt in range(3):
        if sh({}, "python3", "scripts/calibrate.py", *done, e): sys.exit(f"calibration failed for {e}")
        d2 = probe(e, tier, mode, f"probe-{e}-{tier}-{mode}" + (f"-r{attempt}" if attempt else ""))
        m = json.load(open(os.path.join(d2, "metrics.json")))
        why = m.get("invalid_reasons") or []
        harness = why and all(r.startswith(("calibration drift", "realized mix off")) for r in why)
        if m.get("valid") or not harness or attempt == 2: break
        print(f"[drive] {e}: {why}; calibrating again from {len(done) + 1} probes pooled", flush=True)
        done.append(d2)
    if not m.get("valid"): sys.exit(f"calibrated probe for {e} is invalid: {m.get('invalid_reasons')} ({d2})")
    P = CFG["protocol"]
    # no step held: the knee is below the probe's first step, so the measured ladder is centred on half of it
    # an engine that never meets the latency SLO is measured around the highest rate it answers without failures
    k = (m.get("answering_knee_rps") if m.get("slo_unreachable") else m.get("knee_offered_rps")) or P["probe_ladder"][0] / 2
    # measured ladder: the step below the probe knee, the knee, and the next step up (each a full plateau)
    ladder = [round(k * 0.75, 1), round(k, 1), round(k * 1.5, 1)]
    size_calibration(e, tier, mode, done + [d2], ladder[0])
    json.dump({"probe_run": os.path.basename(d2), "probe_knee": k, "ladder": ladder},
              open(os.path.join(ROOT, "engines", e, f"probe-{tier}-{mode}.json"), "w"), indent=1)
    return ladder

def write_ladder(e, tier, mode, suite):
    """Finds roughly where an engine stops holding the write-only load (short doubling steps), then places the measured
    steps from below that point to well past it. No calibration: the load is counted in shoppers, not requests."""
    W, P = CFG["writes"], CFG["protocol"]; lad = W["probe_ladder"][suite]
    for i in range(3):
        rid = f"probe-{e}-{tier}-{mode}-{suite}" + (f"-r{i}" if i else "")
        sh({"LADDER": ",".join(map(str, lad)), "PLATEAU_S": str(P["probe_plateau_s"]), "WARMUP_S": "30", "RUN_ID": rid,
            "RESULTS": os.path.join(ROOT, "results", "_probes")}, "bash", "scripts/run.sh", e, tier, mode, "0", suite)
        d = os.path.join(ROOT, "results", "_probes", rid); m = json.load(open(os.path.join(d, "metrics.json")))
        if not m.get("valid"): sys.exit(f"{suite} probe for {e} is invalid: {m.get('invalid_reasons')} ({d})")
        k = m.get("answering_knee_rps") if m.get("slo_unreachable") else m.get("knee_offered_rps")
        if k != lad[-1]: break
        lad = [k * f for f in (1, 2, 4, 8)]
    k = k or lad[0] / 2
    return [round(k * f, 3) for f in W["ladder_around_knee"]]

def writes(es, tier, mode, trials, suites):
    for e in es:
        if sh({}, "bash", "scripts/prepare.sh", e, tier, mode): sys.exit(f"prepare failed for {e}")
    lad = {(e, s): write_ladder(e, tier, mode, s) for e in es for s in suites}
    for s in suites:
        for e, t in order(es, trials):
            sh({"LADDER": ",".join(map(str, lad[e, s]))}, "bash", "scripts/run.sh", e, tier, mode, str(t), s)
    sh({}, "python3", "scripts/report.py", "aggregate", "results", "report")

def dataset_path():
    sc = str(os.environ.get("SCALE") or CFG["dataset"]["scale"])
    name = "canonical.json" if float(sc) == 1.0 else f"canonical-s{sc}.json"
    return os.environ.get("DATASET") or os.path.join(ROOT, "dataset", ".generated", name)

def main():
    os.environ["DATASET"] = dataset_path()   # prepare.sh generates it if missing; every run uses the same frozen file
    a = argparse.ArgumentParser(); a.add_argument("cmd"); a.add_argument("engine", nargs="?")
    a.add_argument("--engines", default=""); a.add_argument("--tier", default="a"); a.add_argument("--mode", default="knee")
    a.add_argument("--suites", default="orders,writes")
    a.add_argument("--trials", type=int, default=CFG["protocol"]["trials"]); o = a.parse_args()
    es = [x for x in o.engines.split(",") if x]
    if o.cmd == "plan":
        for e, t in order(es, o.trials): print(f"trial {t}: {e}")
    elif o.cmd == "probe": print(calibrated_ladder(o.engine, o.tier, o.mode))
    elif o.cmd == "admin-fixed":
        # not gated: each engine prepared, then admin alone at the same operations per minute, then the report
        P = CFG["protocol"]
        for e in es:
            if sh({}, "bash", "scripts/prepare.sh", e, o.tier, o.mode): sys.exit(f"prepare failed for {e}")
        for e in es:
            sh({"LADDER": "1", "PLATEAU_S": os.environ.get("PLATEAU_S", str(P["plateau_s"]))}, "bash", "scripts/run.sh", e, o.tier, o.mode, "1", "admin_fixed")
        sh({}, "python3", "scripts/report.py", "aggregate", "results", "report")
    elif o.cmd == "writes": writes(es, o.tier, o.mode, o.trials, [s for s in o.suites.split(",") if s])
    elif o.cmd == "run":
        import time; started = time.time(); lad = {}
        for e in es:
            if sh({}, "bash", "scripts/prepare.sh", e, o.tier, o.mode): sys.exit(f"prepare failed for {e}")
            lad[e] = calibrated_ladder(e, o.tier, o.mode)
        for e, t in order(es, o.trials):
            sh({"LADDER": ",".join(map(str, lad[e]))}, "bash", "scripts/run.sh", e, o.tier, o.mode, str(t), "funnel")
        for e in es: sh({}, "bash", "scripts/run.sh", e, o.tier, o.mode, "1", "races")
        sh({}, "python3", "scripts/report.py", "aggregate", "results", "report")
        bad = []
        for r in sorted(os.listdir(os.path.join(ROOT, "results"))):
            m = os.path.join(ROOT, "results", r, "metrics.json")
            if os.path.exists(m) and os.path.getmtime(m) >= started and not json.load(open(m)).get("valid", True): bad.append(r)
        print("invalid runs in this campaign (re-run them before publishing):", ", ".join(bad) if bad else "none")
        sys.exit(1 if bad else 0)

if __name__ == "__main__":
    main()
