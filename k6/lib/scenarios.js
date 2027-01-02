// Builds k6 options from bench.json: one arrival-rate scenario per bucket, rate = share x total.
export function bucketRates(mix, total) {
  const out = {}; for (const [b, s] of Object.entries(mix)) out[b] = s * total; return out;
}
export function ladderStages(cfg, ladder, plateauS, warmupS, warmupRate) {
  const ramp = cfg.protocol.ramp_s;
  const st = [];
  if (warmupS > 0) { st.push({ target: warmupRate, duration: '1s' }, { target: warmupRate, duration: `${warmupS - 1}s` }); }
  for (const r of ladder) st.push({ target: r, duration: `${ramp}s` }, { target: r, duration: `${plateauS - ramp}s` });
  return st;
}
// returns k6 options.scenarios for the funnel
export function funnelScenarios(cfg, env, calib = {}) {
  const ladder = (env.LADDER || '').split(',').filter(Boolean).map(Number);
  if (!ladder.length) throw new Error('LADDER (total req/s per step) is required');
  const plateau = Number(env.PLATEAU_S || cfg.protocol.plateau_s), warm = Number(env.WARMUP_S ?? cfg.protocol.warmup_s);
  const warmRate = Number(env.WARMUP_RATE || ladder[0]);
  const maxVUs = Number(env.MAX_VUS || cfg.loadgen.max_vus);
  const only = (env.BUCKETS || '').split(',').filter(Boolean);
  const sc = {};
  for (const [b, share0] of Object.entries(cfg.mix)) {
    if (only.length && !only.includes(b)) continue;
    const share = env.STANDALONE ? share0 / only.reduce((a, k) => a + cfg.mix[k], 0) : share0;   // standalone: selected buckets fill the whole rate
    // calib[b] = requests per iteration measured by `make calibrate`; iteration rate = request rate / that
    const k = 1 / (calib[b] || 1);
    const st = ladderStages(cfg, ladder.map((r) => r * share * k), plateau, warm, warmRate * share * k);
    // k6 wants integer rates: express every rate per hour. Per minute was too coarse for a bucket with large journeys (admin
    // at 0.4 operations a minute ran at 1, its floor: 2.6 times its share), and off by up to a third elsewhere at low rates.
    const pa = Math.min(maxVUs, Math.max(2, Math.ceil(ladder[ladder.length - 1] * share * k * 2)));
    // fixed-work check: admin pinned to ADMIN_OPS_PER_MIN operations per minute on every step, uncalibrated
    if (b === 'admin' && env.ADMIN_OPS_PER_MIN) {
      const r = Number(env.ADMIN_OPS_PER_MIN);
      sc[b] = { executor: 'ramping-arrival-rate', exec: b, startRate: r, timeUnit: '1m', preAllocatedVUs: Math.max(2, Math.ceil(r / 6)), maxVUs: Math.max(10, Math.ceil(r)),
        stages: st.map((x) => ({ duration: x.duration, target: r })), tags: { bucket: b } };
      continue;
    }
    sc[b] = { executor: 'ramping-arrival-rate', exec: b, startRate: Math.max(1, Math.round(warmRate * share * k * 3600)), timeUnit: '1h',
      preAllocatedVUs: pa, maxVUs: Math.max(pa, Math.ceil(maxVUs * Math.max(share, 0.05))),
      stages: st.map((x) => ({ duration: x.duration, target: Math.max(1, Math.round(x.target * 3600)) })),
      tags: { bucket: b } };
  }
  return sc;
}
// Write-only load (k6/writes.js): LADDER is shoppers a second, the same shoppers on every engine, so no calibration is
// needed. cartShare of them only build and edit a cart; the others place and pay an order.
export function writeScenarios(cfg, env, cartShare) {
  const ladder = (env.LADDER || '').split(',').filter(Boolean).map(Number);
  if (!ladder.length) throw new Error('LADDER (shoppers a second per step) is required');
  const plateau = Number(env.PLATEAU_S || cfg.protocol.plateau_s), warm = Number(env.WARMUP_S ?? cfg.protocol.warmup_s);
  const maxVUs = Number(env.MAX_VUS || cfg.loadgen.max_vus), top = Math.max(...ladder);
  const sc = {};
  for (const [name, share] of [['cart', cartShare], ['checkout', 1 - cartShare]]) {
    if (share <= 0) continue;
    const perHour = (r) => Math.max(1, Math.round(r * share * 3600));
    // an order waits twice on the payment gateway, so a healthy one takes seconds: VUs for 6 s of arrivals are ready up front
    const pa = Math.min(maxVUs, Math.max(10, Math.ceil(top * share * 6)));
    sc[name] = { executor: 'ramping-arrival-rate', exec: name, startRate: perHour(ladder[0]), timeUnit: '1h', preAllocatedVUs: pa,
      maxVUs: Math.max(pa, Math.ceil(maxVUs * share)), stages: ladderStages(cfg, ladder, plateau, warm, ladder[0]).map((x) => ({ duration: x.duration, target: perHour(x.target) })),
      tags: { bucket: name } };
  }
  return sc;
}
export function stepBoundaries(cfg, ladder, plateauS, warmupS) {
  // seconds from test start: [{step, rate, start, end}] for plateau stats (ramp excluded)
  const out = []; let t = warmupS; const ramp = cfg.protocol.ramp_s;
  ladder.forEach((r, i) => { out.push({ step: i, rate: r, start: t + ramp, end: t + plateauS }); t += plateauS; });
  return out;
}
