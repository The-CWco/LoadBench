#!/usr/bin/env python3
"""publish.py RESULTS_DIR OUT_DIR - copy the measured runs of a campaign into a directory that can be made public.

Kept: every funnel, write-only and races run, with the raw files report.py computes from, so anyone can recompute the figures.
Left out: calibration probes, adapter contract checks, logs/ and run/ (they hold the generated test credentials).
Redacted: the mock gateway's payment client secrets, and k6's setup_data (session tokens).
Fails if any password, token or key the harness generated is still present in what was written."""
import gzip, json, os, re, shutil, subprocess, sys

SECRET_NAME = re.compile(r"pass|secret|token|key$|_key|trust|cookie", re.I)
CLIENT_SECRET = re.compile(rb"pi_[A-Za-z0-9]+_secret[A-Za-z0-9_]*")

def secrets_in(o, name="", found=None):
    """Values of credential-named fields in a run's handles (generated test credentials)."""
    found = set() if found is None else found
    if isinstance(o, dict):
        for k, v in o.items(): secrets_in(v, k, found)
    elif isinstance(o, list):
        for v in o: secrets_in(v, name, found)
    elif isinstance(o, str) and len(o) >= 8 and SECRET_NAME.search(name) and name not in ("key",):
        found.add(o.encode())
    return found

def redact(name, data):
    if name == "gateway_events.json": return CLIENT_SECRET.sub(b"pi_REDACTED", data)
    if name == "k6_summary.json":
        j = json.loads(data); j.pop("setup_data", None)
        return json.dumps(j, indent=1).encode()
    return data

def main(src, out):
    if os.path.exists(out) and os.listdir(out): sys.exit(f"{out} is not empty")
    secrets, n = set(), 0
    for run in sorted(os.listdir(src)):
        d = os.path.join(src, run); m = os.path.join(d, "manifest.json")
        if not os.path.isfile(m) or json.load(open(m)).get("suite", "funnel") not in ("funnel", "races", "writes", "orders"): continue
        h = os.path.join(d, "run", "handles.json")
        if os.path.exists(h): secrets |= secrets_in(json.load(open(h)))
        os.makedirs(os.path.join(out, run))
        for f in sorted(os.listdir(d)):
            if os.path.isfile(os.path.join(d, f)):
                data = redact(f, open(os.path.join(d, f), "rb").read())
                open(os.path.join(out, run, f), "wb").write(data)
        n += 1
    # metrics.json is recomputed from the files just written (the run's own copy was computed while samplers were still
    # appending), so what is published always follows from what is published
    report = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report.py")
    for run in sorted(os.listdir(out)):
        subprocess.run([sys.executable, report, "run", os.path.join(out, run)], check=True, stdout=subprocess.DEVNULL)
    left = []
    for root, _, files in os.walk(out):
        for f in files:
            p = os.path.join(root, f); b = (gzip.open(p) if p.endswith(".gz") else open(p, "rb")).read()
            left += [p for s in secrets if s in b][:1]
            if CLIENT_SECRET.search(b): left.append(p)
    if left: shutil.rmtree(out); sys.exit(f"credentials still present, nothing kept: {sorted(set(left))[:10]}")
    print(f"{n} runs written to {out}; checked against {len(secrets)} generated credentials: none present")

if __name__ == "__main__":
    main(*sys.argv[1:3])
