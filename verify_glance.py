# Independent check of every number in "At a glance", from raw stats.csv / invariants.json / per-run metrics.json
import csv, json, glob, os, re, collections
md = open('/tmp/after/REPORT.md').read(); glance = md.split('## Table A')[0]
T = json.load(open('/tmp/after/tables.json')); checked = 0; bad = []
def eq(a, b, what, tol=0.05):
    global checked; checked += 1
    if not (a == b or (a is not None and b is not None and abs(a - b) <= tol)): bad.append((what, a, b))
for row in T['G']['engines']:
    d = next(os.path.dirname(f) for f in glob.glob('/tmp/sel/*/manifest.json')
             if (m := json.load(open(f)))['engine'] == row['engine'] and m['mode'] == row['mode'] and m.get('suite', 'funnel') == 'funnel')
    m = json.load(open(d + '/metrics.json'))
    stats = list(csv.DictReader(open(d + '/stats.csv')))
    for s, got in zip(m['stages'], row['steps']):
        by = collections.defaultdict(list)
        for r in stats:
            if s['start'] <= float(r['ts']) <= s['end']: by[r['unit']].append(r)
        cpu = 0; rss = collections.defaultdict(float)
        for xs in by.values():
            if xs[0]['role'] not in ('app', 'worker', 'db', 'cache'): continue
            cpu += (int(xs[-1]['cpu_ns']) - int(xs[0]['cpu_ns'])) / 1e9 / (float(xs[-1]['ts']) - float(xs[0]['ts']))   # cores
            for x in xs: rss[round(float(x['ts']))] += int(x['rss_bytes']) / 2**20
        eq(1000 * cpu / s['aggregate_all']['rps'], got['cpu_ms'], (row['engine'], got['offered'], 'cpu_ms'), 0.2)
        eq(max(rss.values()), got['mem_mb'], (row['engine'], got['offered'], 'mem'), 1)
        for k in ('p95', 'p99', 'ok_rps', 'shed_pct'): eq(s['aggregate'][k], got[k], (row['engine'], got['offered'], k))
    held = None
    for s in m['stages']:
        a = s['aggregate']
        if (a['n'] < 100 or a['p95'] <= 500) and (a['n'] < 500 or a['p99'] <= 1500) and a['true_fail_pct'] < .5 and a['dropped_pct'] < 1: held = s['offered_rps']
        else: break
    eq(held, row['held_rps'], (row['engine'], 'held'))
    eq(held == m['ladder'][-1], row['lower_bound'], (row['engine'], 'lower bound'))
for row in T['G']['races']:
    d = '/tmp/sel/' + row['run']; inv = json.load(open(d + '/invariants.json'))
    for i, k in ((2, 'oversold_units'), (3, 'negative_stock_rows'), (4, 'ledger_mismatch_rows'), (5, 'coupon_overburns'), (6, 'duplicate_orders_per_cart'), (7, 'duplicate_captures')):
        eq(int(row['cells'][i].strip('*')), inv[k], (row['engine'], k))
print(checked, 'checks,', len(bad), 'mismatches', bad[:20])
