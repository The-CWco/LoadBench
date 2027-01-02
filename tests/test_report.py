import gzip, json, os, shutil, sys, tempfile, unittest, datetime as dt
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import report, yaml
CFG = yaml.safe_load(open(os.path.join(os.path.dirname(__file__), "..", "bench.yaml")))

def iso(t): return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat().replace("+00:00", "Z")

def make_run(root, name, step_lat, step_drop=(0, 0), exit_code=0, mix=None, engine="x", trial=1, retries=0, organic=0, fuzz_leak=False):
    d = os.path.join(root, name); os.makedirs(d)
    T0 = 1_800_000_000.0; man = {"engine": engine, "tier": "a", "mode": "knee", "trial": trial, "suite": "funnel", "ladder": [10, 20],
        "plateau_s": 60, "warmup_s": 10, "ramp_s": 5, "bench": CFG, "db_kind": "pg"}
    json.dump(man, open(os.path.join(d, "manifest.json"), "w"))
    mix = mix or CFG["mix"]
    lines = [json.dumps({"type": "Point", "metric": "vus", "data": {"time": iso(T0), "value": 1, "tags": {}}})]
    for i, rate in enumerate([10, 20]):
        a = T0 + 10 + 60 * i + 5
        for s in range(55):
            for b, sh in mix.items():
                if b == "webhook": continue
                for k in range(round(rate * sh * 10)):          # 10x so shares are exact
                    lines.append(json.dumps({"type": "Point", "metric": "lat", "data": {"time": iso(a + s + k / 1000), "value": step_lat[i],
                        "tags": {"svc": "internal", "outcome": "fail_leak" if (fuzz_leak and b == "fuzz" and k % 4 == 0) else "ok", "bucket": b, "cls": "c_" + b}}}))
        if step_drop[i]:
            lines.append(json.dumps({"type": "Point", "metric": "dropped_iterations", "data": {"time": iso(a + 10), "value": step_drop[i], "tags": {"scenario": "browse"}}}))
    with gzip.open(os.path.join(d, "k6.json.gz"), "wt") as f: f.write("\n".join(lines))
    open(os.path.join(d, "k6_exit"), "w").write(str(exit_code))
    wh = [{"at": (T0 + 10 + 60 * i + 5 + s) * 1000, "status": 200, "ms": 5, "replay": True, "attempt": 0} for i, rate in enumerate([10, 20]) for s in range(55) for _ in range(round(rate * mix["webhook"] * 10))]
    wh += [{"at": (T0 + 16 + s % 50) * 1000, "status": 500, "ms": 5, "replay": False, "attempt": 1 + s % 5} for s in range(retries)]
    wh += [{"at": (T0 + 16 + s % 50) * 1000, "status": 200, "ms": 5, "replay": False, "attempt": 0} for s in range(organic)]
    json.dump({"deliveries": wh, "events": [{"type": "payment_intent.succeeded", "created": (T0 + 20) * 1000, "data": {"intent_id": "pi_1"}},
               {"type": "payment_intent.succeeded", "created": (T0 + 21) * 1000, "data": {"intent_id": "pi_2"}}],
               "intents": [{"id": "pi_1", "fault": "delayed", "status": "succeeded"}, {"id": "pi_2", "fault": "duplicate", "status": "succeeded"}]},
              open(os.path.join(d, "gateway_events.json"), "w"))
    json.dump([{"id": "o1", "created_at": T0 + 20, "paid_at": T0 + 25, "intent": "pi_1"}, {"id": "o2", "created_at": T0 + 21, "paid_at": None, "intent": "pi_2"}],
              open(os.path.join(d, "orders.json"), "w"))
    return d

def calib_ns():
    """calibrate.py's and drive.py's functions, without running their command lines."""
    ns = {"__file__": os.path.join(os.path.dirname(__file__), "..", "scripts", "calibrate.py")}
    exec(open(ns["__file__"]).read().split("*runs, engine")[0], ns)
    return ns

def make_probe(root, ok_pct, kills=()):
    d = os.path.join(root, f"p{ok_pct}-{len(os.listdir(root))}"); os.makedirs(d)
    json.dump({"stages": [{"passes_slo": True, "end": 100, "aggregate": {"ok_pct": ok_pct}}]}, open(os.path.join(d, "metrics.json"), "w"))
    open(os.path.join(d, "stats.csv"), "w").write("ts,unit,role,cpu_ns,mem_bytes,rss_bytes,oom_kill\n" + "".join(f"{t},s,app,0,0,0,{n}\n" for t, n in ((1, 0),) + tuple(kills)))
    return d

class Calibration(unittest.TestCase):
    def setUp(self): self.root = tempfile.mkdtemp()
    def tearDown(self): shutil.rmtree(self.root)
    def test_refuses_a_dead_or_killed_engine(self):
        no = calib_ns()["refusal"]
        self.assertIsNone(no(make_probe(self.root, 99.0)))
        self.assertIn("not answering", no(make_probe(self.root, 0.0)))
        self.assertIn("OOM", no(make_probe(self.root, 99.0, kills=((50, 1),))))
        self.assertIsNone(no(make_probe(self.root, 99.0, kills=((500, 1),))))   # past the measured steps: overload
    def test_sizing_asks_for_more_journeys(self):
        import drive
        cal = {"browse": 6.0, "cart": 4.0, "checkout": 1.0, "auth": 4.3, "_journeys": {"browse": 300, "cart": 100, "checkout": 2, "auth": 39}}
        need = drive.short_of_journeys(cal, 24.0)     # only auth is short: checkout's journeys are one request each
        self.assertAlmostEqual(need, 61 * 4.3 / (0.05 * 24) * 1.1, delta=2)
        cal["_journeys"]["auth"] = 100
        self.assertEqual(drive.short_of_journeys(cal, 24.0), 0)

class T(unittest.TestCase):
    def setUp(self): self.root = tempfile.mkdtemp()
    def tearDown(self): shutil.rmtree(self.root)
    def test_knee_and_passing(self):
        m = report.run(make_run(self.root, "r1", (100, 900)))
        self.assertTrue(m["valid"]); self.assertEqual(m["knee_offered_rps"], 10)
        self.assertTrue(m["stages"][0]["passes_slo"]); self.assertFalse(m["stages"][1]["passes_slo"])
    def test_dropped_is_a_result_not_invalid(self):
        m = report.run(make_run(self.root, "r2", (100, 100), step_drop=(0, 500)))
        self.assertTrue(m["valid"], m["invalid_reasons"])
        s = m["stages"][1]["aggregate"]; self.assertEqual(s["dropped"], 500); self.assertGreater(s["true_fail_pct"], 1)
        self.assertEqual(m["knee_offered_rps"], 10)
    def test_k6_exit(self):
        self.assertTrue(report.run(make_run(self.root, "r3", (100, 100), exit_code=99))["valid"])
        self.assertFalse(report.run(make_run(self.root, "r4", (100, 100), exit_code=107))["valid"])
    def test_at_a_glance(self):
        make_run(self.root, "g1", (100, 900)); make_run(self.root, "g2", (100, 100), engine="y")
        for n in ("g1", "g2"): report.run(os.path.join(self.root, n))
        out = os.path.join(self.root, "_out"); T = report.aggregate(self.root, out)
        x, y = T["G"]["engines"]
        self.assertEqual((x["held_rps"], x["lower_bound"], x["why"]), (10, False, "p95 at 20"))
        self.assertEqual((y["held_rps"], y["lower_bound"]), (20, True))     # top step tried: the limit is unknown
        md = open(os.path.join(out, "REPORT.md")).read()
        self.assertIn("\u2265 20", md); self.assertIn("load_x_a_knee_all_10-20_p95-500.svg", md)
        import xml.dom.minidom
        for f in report.report_views.charts(T["G"]): xml.dom.minidom.parse(os.path.join(out, f))
    def test_race_cells_show_unanswered_attempts(self):
        run = {"run": "r", "engine": "x", "tier": "a", "races": {"last_units:won": 0, "last_units:engine_error": 4},
               "invariants": {"oversold_units": 2}}
        run["races"].update({"double_submit:won": 1, "double_submit:adapter_error": 3})
        row = report.report_views.race_row(run, {"last_units": {"vus": 4, "stock": 2}, "double_submit": {"vus": 2}})
        self.assertEqual(row["outcomes"][:3], ["0 won of 2 in stock, 4 errors or timeouts", None, "1 accepted, 3 never raced"])
        self.assertEqual(row["broken"][0], "**2**")
    def test_views_use_each_runs_slo_and_every_trials_reason(self):
        make_run(self.root, "s1", (100, 900)); make_run(self.root, "s2", (100, 100), step_drop=(0, 500), trial=2)
        for n in ("s1", "s2"): report.run(os.path.join(self.root, n))
        row, = report.aggregate(self.root, os.path.join(self.root, "_o"))["G"]["engines"]
        self.assertEqual(row["why"], "p95, failures, drops at 20")
        p = os.path.join(self.root, "s2", "manifest.json"); man = json.load(open(p))
        man["bench"] = {**CFG, "slo": {**CFG["slo"], "p95_ms": 50}}; json.dump(man, open(p, "w"))
        report.run(os.path.join(self.root, "s2"))
        out = os.path.join(self.root, "_o2"); rows = report.aggregate(self.root, out)["G"]["engines"]
        self.assertEqual(sorted(r["slo"]["p95_ms"] for r in rows), [50, 500])
    def test_manifest_names_cannot_inject_markup(self):
        make_run(self.root, "h1", (100, 100), engine="</text><script>a|b"); report.run(os.path.join(self.root, "h1"))
        out = os.path.join(self.root, "_o"); T = report.aggregate(self.root, out)
        import xml.dom.minidom
        for f, svg in report.report_views.charts(T["G"]).items():
            self.assertNotIn("<script", svg); self.assertNotIn("/", f); xml.dom.minidom.parseString(svg)
        self.assertNotIn("<script", "\n".join(report.report_views.markdown(T["G"])))
    def test_mix_gate(self):
        bad = dict(CFG["mix"]); bad["browse"] = 0.70; bad["cart"] = 0.07
        m = report.run(make_run(self.root, "r5", (100, 100), mix=bad))
        self.assertFalse(m["valid"]); self.assertIn("mix", " ".join(m["invalid_reasons"]))
        m2 = report.run(make_run(self.root, "r6", (100, 100)))
        self.assertTrue(m2["valid"]); self.assertLess(m2["stages"][0]["mix_max_dev_pp"], 0.5)
    def test_retries_do_not_move_mix(self):
        base = report.run(make_run(self.root, "q1", (100, 100)))["stages"][0]["mix_pct"]
        m = report.run(make_run(self.root, "q2", (100, 100), retries=3000))
        self.assertTrue(m["valid"], m["invalid_reasons"])
        self.assertEqual(m["stages"][0]["mix_pct"], base)
        self.assertEqual(m["stages"][0]["by_cls"]["webhook"]["retries"], 3000)
    def test_organic_webhooks_count_in_checkout_and_calibration(self):
        m = report.run(make_run(self.root, "q3", (100, 100), organic=500))
        s0 = m["stages"][0]["mix_pct"]
        self.assertGreater(s0["checkout"], 100 * CFG["mix"]["checkout"])       # uncalibrated: checkout grows by the webhooks
        self.assertAlmostEqual(s0["webhook"], 100 * CFG["mix"]["webhook"], delta=0.5)   # replay bucket unchanged
    def test_fuzz_5xx_is_a_finding_not_the_knee(self):
        m = report.run(make_run(self.root, "z1", (100, 100), fuzz_leak=True))
        self.assertEqual(m["knee_offered_rps"], 20)            # headline excludes fuzz
        self.assertIsNone(m["knee_all_traffic_rps"])           # spec's all-traffic rule fails at every step
        self.assertGreater(m["fuzz_findings"]["leaks"], 0)
        T = report.aggregate(self.root, os.path.join(self.root, "_o"))
        self.assertGreater(T["D"][0]["fuzz_leaks"], 0)
    def test_percentiles_need_samples_beyond_them(self):
        slo = {"p95_ms": 500, "p99_ms": 1500, "true_fail_pct": 0.5, "dropped_pct": 1.0}
        base = {"p95": 400, "p99": 2000, "true_fail_pct": 0, "dropped_pct": 0}
        self.assertTrue(report.passes({**base, "n": 120}, slo))       # p99 of 120 samples is one request: not judged
        self.assertFalse(report.passes({**base, "n": 600}, slo))      # 6 samples beyond p99: judged, fails
        self.assertFalse(report.passes({**base, "p95": 900, "n": 150}, slo))
        self.assertFalse(report.passes({**base, "p99": 100, "n": 50, "true_fail_pct": 2}, slo))   # failures always count
    def test_recovery(self):
        m = report.run(make_run(self.root, "r7", (100, 100)))
        self.assertEqual(m["webhook_recovery"]["faulted"], 2); self.assertEqual(m["webhook_recovery"]["rate_pct"], 50.0)
    def test_aggregate_conservative_knee(self):
        for t, lat in ((1, (100, 100)), (2, (100, 900)), (3, (100, 100))):
            report.run(make_run(self.root, f"x{t}", lat, trial=t))
        T = report.aggregate(self.root, os.path.join(self.root, "_out"))
        a = [r for r in T["A"] if r["class"] == "aggregate"][0]
        self.assertEqual(a["trials"], 3); self.assertEqual(a["knee_offered_rps"]["median"], 20); self.assertEqual(a["knee_offered_rps"]["min"], 10)
        self.assertAlmostEqual(a["p95"]["median"], 100)       # numbers come from the step every trial passed
        self.assertTrue(os.path.exists(os.path.join(self.root, "_out", "REPORT.md")))
    def add_points(self, d, points, calibration=None):
        with gzip.open(os.path.join(d, "k6.json.gz"), "rt") as f: lines = f.read().split("\n")
        lines += [json.dumps({"type": "Point", "metric": m, "data": {"time": iso(t), "value": v, "tags": tags}}) for m, t, v, tags in points]
        with gzip.open(os.path.join(d, "k6.json.gz"), "wt") as f: f.write("\n".join(lines))
        if calibration:
            p = os.path.join(d, "manifest.json"); man = json.load(open(p)); man["calibration"] = calibration; json.dump(man, open(p, "w"))

    def test_drift_counts_the_requests_the_mix_counted(self):
        # one request per admin journey, calibrated as 1: fuzz and webhooks are in the mix but not in the SLO aggregate,
        # and weighting the mix by that aggregate read this as about 0.91 (a false drift)
        d = make_run(self.root, "d1", (100, 100))
        n = round(10 * CFG["mix"]["admin"] * 10) * 55                  # the first step's admin requests; step 2 has twice
        T0 = 1_800_000_000.0
        self.add_points(d, [("iterations", T0 + 10 + 60 * i + 6, n * (i + 1), {"scenario": "admin"}) for i in (0, 1)], {"admin": 1.0})
        m = report.run(d)
        self.assertEqual(m["calibration_drift"], {}); self.assertTrue(m["valid"], m["invalid_reasons"])
        self.assertEqual(m["req_per_iter"]["admin"], 1.0)

    def test_an_engine_slower_than_the_slo_is_still_calibrated_and_reported(self):
        m = report.run(make_run(self.root, "slow1", (900, 900)))
        self.assertTrue(m["slo_unreachable"]); self.assertIsNone(m["knee_offered_rps"])
        self.assertEqual((m["answering_step"], m["req_per_iter_basis"]), (1, "held"))
        queueing = report.run(make_run(self.root, "slow2", (900, 5000)))   # past twice the lightest p95: not answering
        self.assertEqual(queueing["answering_step"], 0)
        self.assertFalse(report.run(make_run(self.root, "fast", (100, 900)))["slo_unreachable"])

    def test_admin_kinds_are_weighted_by_the_config_not_by_the_draw(self):
        d = make_run(self.root, "k1", (100, 100))
        T0 = 1_800_000_000.0; pts = []
        # drawn: 1 batch of 100 and 3 single requests of each other kind; bulk_stock never finished
        for k, (op, size, times) in enumerate((("bulk_price", 100, 1), ("order_list", 1, 3), ("export", 1, 3))):
            for j in range(times):
                pts.append(("journey_requests", T0 + 20 + k + j, size, {"bucket": "admin", "op": op}))
                pts.append(("journey_ops", T0 + 20 + k + j, 1, {"bucket": "admin", "op": op}))
        for j in range(20):   # journeys that could not log in made no request: they must not shrink the batch's size
            pts.append(("journey_requests", T0 + 30 + j, 0, {"bucket": "admin", "op": "bulk_price"}))
        pts.append(("iterations", T0 + 20, 7, {"scenario": "admin"}))
        self.add_points(d, pts)
        m = report.run(d)
        w = CFG["journey"]["admin"]
        want = (100 * w["bulk_price"] + w["order_list"] + w["export"]) / (w["bulk_price"] + w["order_list"] + w["export"])
        self.assertAlmostEqual(m["req_per_iter"]["admin"], want, places=2)
        self.assertEqual(m["req_unsized_kinds"], ["admin:bulk_stock"])

    def test_oom_kill_that_takes_the_container_down_is_counted(self):
        r = lambda ts, cpu, mem, oom: {"ts": ts, "unit": "bench-x-db-1", "role": "db", "cpu_ns": cpu, "mem_bytes": mem, "rss_bytes": mem, "oom_kill": oom}
        R = report.res_window([r(1, 10**9, 2**20, 0), r(2, 2 * 10**9, 2**20, 1), r(3, 0, 0, 0), r(4, 0, 0, 0)], 0, 10, 2)["db"]
        self.assertEqual(R["oom"], 1); self.assertGreaterEqual(R["cpu_avg"], 0)
    def test_percentile(self):
        self.assertEqual(report.pct([1, 2, 3, 4], 0.5), 2.5); self.assertIsNone(report.pct([], .5))

class WriteLoad(unittest.TestCase):
    """The write-only suites: what counts as saturation, what counts as a deadlock, and that neither hides the other."""
    def setUp(self): self.root = tempfile.mkdtemp()
    def tearDown(self): shutil.rmtree(self.root)
    def make(self, name, paid=(55, 110), ms=(50, 50), results=({}, {}), deadlocks=(0, 0), suite="orders", trial=1, log=""):
        """Two steps of 1 and 2 shoppers a second, 55 s measured each. deadlocks: how many the database counts in each step."""
        d = os.path.join(self.root, name); os.makedirs(d); T0 = 1_800_000_000.0
        json.dump({"engine": "x", "tier": "a", "mode": "knee", "trial": trial, "suite": suite, "ladder": [1, 2], "plateau_s": 60, "warmup_s": 10, "ramp_s": 5,
                   "bench": CFG, "db_kind": "pg", "buckets": "checkout"}, open(os.path.join(d, "manifest.json"), "w"))
        pt = lambda m, t, v, **tags: json.dumps({"type": "Point", "metric": m, "data": {"time": iso(t), "value": v, "tags": tags}})
        lines = [pt("vus", T0, 1)]; orders = []; act = ["ts,active,idle_in_tx,lock_waiting,total,deadlocks"]; total = 3   # 3 from before the run
        for i in (0, 1):
            a = T0 + 10 + 60 * i + 5; n = 55 * (i + 1)
            for k in range(n * 4):   # an order here is 3 writes and 1 read
                lines.append(pt("lat", a + 54.9 * k / (n * 4), ms[i], svc="internal", outcome="ok", bucket="checkout", cls="c", rw="r" if k % 4 == 0 else "w"))
            for r, c in {"placed": n, **results[i]}.items(): lines.append(pt("order_results", a + 20, c, result=r))
            orders += [{"id": f"{i}-{k}", "created_at": a + 54.9 * k / max(paid[i], 1), "paid_at": a + 60} for k in range(paid[i])]
            for s in range(0, 60):
                if s == 30: total += deadlocks[i]
                act.append(f"{a - 5 + s},1,0,0,5,{total}")
        with gzip.open(os.path.join(d, "k6.json.gz"), "wt") as f: f.write("\n".join(lines))
        open(os.path.join(d, "k6_exit"), "w").write("0"); open(os.path.join(d, "dbact.csv"), "w").write("\n".join(act)); open(os.path.join(d, "deadlocks.log"), "w").write(log)
        json.dump(orders, open(os.path.join(d, "orders.json"), "w")); json.dump({"deliveries": [], "events": [], "intents": []}, open(os.path.join(d, "gateway_events.json"), "w"))
        return d
    def test_rates_and_held_step(self):
        m = report.run(self.make("a")); w = [s["writes"] for s in m["stages"]]
        self.assertTrue(m["valid"], m["invalid_reasons"]); self.assertEqual(m["knee_offered_rps"], 2)
        self.assertEqual([x["orders_paid_rps"] for x in w], [1.0, 2.0]); self.assertEqual([x["write_rps"] for x in w], [3.0, 6.0]); self.assertEqual(w[0]["write_share_pct"], 75.0)
    def test_fast_answers_but_orders_fall_behind(self):
        m = report.run(self.make("a", paid=(55, 60)))
        self.assertEqual(m["knee_offered_rps"], 1); self.assertFalse(m["stages"][1]["writes"]["orders_kept_up"])
    def test_out_of_stock_is_not_saturation(self):
        m = report.run(self.make("a", paid=(55, 90), results=({}, {"placed": 90, "no_stock": 20})))
        self.assertEqual(m["knee_offered_rps"], 2)                              # the engine kept up: 90 paid and 20 refused for stock
        self.assertFalse(m["valid"]); self.assertIn("stock ran out: 20 of", m["invalid_reasons"][0])   # but the data was wrong for this load
    def test_deadlocks_are_placed_on_their_step(self):
        m = report.run(self.make("a", deadlocks=(0, 4), log='ERROR:  deadlock detected\nCONTEXT:  while locking tuple (0,1) in relation "stock_item"\n'))
        self.assertEqual([s["writes"]["deadlocks_db"] for s in m["stages"]], [0, 4]); self.assertEqual(m["deadlock_tables"], {"stock_item": 1})
        self.assertEqual(m["knee_offered_rps"], 2)                              # retried in time, so no failure: a finding, not saturation
    def test_an_unsampled_database_is_not_zero_deadlocks(self):
        self.assertIsNone(report.deadlocks_between([{"ts": "1", "total": "5"}], 0, 9))
    def test_report_adds_up_deadlocks_over_trials(self):
        for t, dl in ((1, (0, 0)), (2, (0, 2))): report.run(self.make(f"r{t}", trial=t, deadlocks=dl, paid=(55, 110 if t == 1 else 20)))
        out = os.path.join(self.root, "out"); T = report.aggregate(self.root, out); r = T["W"][0]
        self.assertEqual((r["held"]["shoppers"], r["deadlocks_db"], r["deadlocks_from"], r["trials"]), (1, 2, 2, 2))
        self.assertIn("orders fell behind at 2", r["why"])
        md = open(os.path.join(out, "REPORT.md")).read(); self.assertIn("## Write-only load", md); self.assertNotIn("No valid load runs", md)
    def test_ladder_climbs_past_the_probe_knee(self):
        import drive
        seen = []
        def fake_sh(env, *a):
            seen.append(env["LADDER"]); lad = [float(x) for x in env["LADDER"].split(",")]; d = os.path.join(drive.ROOT, "results", "_probes", env["RUN_ID"]); os.makedirs(d, exist_ok=True)
            json.dump({"valid": True, "knee_offered_rps": max([x for x in lad if x <= 40], default=None)}, open(os.path.join(d, "metrics.json"), "w")); return 0
        root, sh = drive.ROOT, drive.sh; drive.ROOT, drive.sh = self.root, fake_sh
        try: lad = drive.write_ladder("x", "a", "knee", "orders")
        finally: drive.ROOT, drive.sh = root, sh
        self.assertEqual(len(seen), 2)                                          # the first ladder's top (16) was held, so it went on
        self.assertEqual(lad, [24, 32, 40, 48, 64])

if __name__ == "__main__": unittest.main()


def test_webhook_shed_needs_retry_after_on_503():
    from report import wh_shed, undelivered
    assert wh_shed({"status": 429})
    assert wh_shed({"status": 503, "retry_after": "1"})
    assert not wh_shed({"status": 503})                       # older records: no header recorded, stays a failure
    assert not wh_shed({"status": 500, "retry_after": "1"})
    assert not wh_shed({"status": 429, "bad_signature": True})
    d = [{"event_id": "a", "attempt": 0, "status": 503, "retry_after": "1"}, {"event_id": "a", "attempt": 1, "status": 200},
         {"event_id": "b", "attempt": 0, "status": 503, "retry_after": "1"}]
    assert undelivered(d, d) == 1


def test_races_that_never_ran_are_invalid():
    from report import judge_races
    cfg = {"last_units": {"vus": 4}, "double_submit": {"vus": 2}, "restock_vs_buy": {"vus": 3}}
    ok = {("last_units", "won"): 1, ("last_units", "lost"): 3, ("double_submit", "won"): 2, ("double_submit", "lost"): 2,
          ("restock_vs_buy", "restocked"): 1, ("restock_vs_buy", "won"): 1, ("restock_vs_buy", "lost"): 2}
    assert judge_races(ok, cfg) == []                                  # out-of-stock losses are normal
    bad = dict(ok); del bad[("restock_vs_buy", "restocked")]; bad[("restock_vs_buy", "script_error")] = 1
    r = judge_races(bad, cfg); assert any("script error" in x for x in r) and any("restock was not applied" in x for x in r)
    sess = {**ok, ("double_submit", "won"): 0, ("double_submit", "lost"): 0, ("double_submit", "adapter_error"): 4}
    r = judge_races(sess, cfg); assert any("never raced" in x for x in r) and any("decisive" in x for x in r)
    short = {k: v for k, v in ok.items() if k[0] != "last_units"}; short[("last_units", "lost")] = 2
    assert any("2 of 4" in x for x in judge_races(short, cfg))
    slow = {**ok, ("last_units", "lost"): 0, ("last_units", "engine_error"): 3}   # timeouts are a finding, not invalid
    assert judge_races(slow, cfg) == []
    nowin = {**ok, ("last_units", "won"): 0, ("last_units", "lost"): 4}
    assert any("nobody won" in x for x in judge_races(nowin, cfg))


def test_calibration_ignores_overloaded_probes():
    import subprocess
    root = os.path.join(os.path.dirname(__file__), "..")
    tmp = tempfile.mkdtemp(); runs = []
    # an overloaded probe (no step held: journeys aborted, thousands of iterations) and a held probe (a few dozen)
    for name, basis, cnt in (("over", "overload", [18800, 17700]), ("held", "held", [300, 66])):
        d = os.path.join(tmp, name); os.makedirs(d); runs.append(d)
        json.dump({"run": name, "req_per_iter_basis": basis, "req_per_iter": {"browse": round(cnt[0] / cnt[1], 3)},
                   "req_iter_counts": {"browse": cnt}}, open(os.path.join(d, "metrics.json"), "w"))
    p = os.path.join(root, "engines", "_fake", "calibration.json"); old = open(p).read() if os.path.exists(p) else None
    try:
        subprocess.run([sys.executable, os.path.join(root, "scripts", "calibrate.py"), *runs, "_fake"], check=True, capture_output=True)
        c = json.load(open(p)); assert abs(c["browse"] - 300 / 66) < 0.01 and c["_from_run"] == "held"
        subprocess.run([sys.executable, os.path.join(root, "scripts", "calibrate.py"), runs[0], "_fake"], check=True, capture_output=True)
        assert json.load(open(p))["_basis"].startswith("overload")
    finally:
        if old is None: os.remove(p)
        else: open(p, "w").write(old)
        shutil.rmtree(tmp)
