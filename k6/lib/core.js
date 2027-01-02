// Shared k6 runtime: config, request wrapper with outcome classification, samplers.
import http from 'k6/http';
import { Counter, Trend } from 'k6/metrics';
import { SharedArray } from 'k6/data';

export const CFG = JSON.parse(open(__ENV.BENCH_JSON || '/bench/run/bench.json'));
export const CALIB = __ENV.CALIBRATION ? JSON.parse(open(__ENV.CALIBRATION)) : {};
// Handles are split: big lists live in SharedArrays (one shared copy; each [i] access parses ONE element),
// small parts are parsed once per VU. Reading a whole SharedArray element per call burns the load generator's CPU.
let _raw = null; const raw = () => _raw || (_raw = JSON.parse(open(__ENV.HANDLES || '/bench/run/handles.json')));
const BIG = ['products', 'customers', 'admin_pool_variants', 'search_terms'];
const _big = {}; for (const k of BIG) _big[k] = new SharedArray('h_' + k, () => raw()[k] || []);
const _small = new SharedArray('h_small', () => { const o = {}; for (const [k, v] of Object.entries(raw())) if (!BIG.includes(k)) o[k] = v; return [o]; });
let _hc = null;
export const H = () => { if (!_hc) { _hc = Object.assign({}, _small[0], _big); } return _hc; };
export const BASE = __ENV.BASE_URL || 'http://127.0.0.1:8080';
export const GW = __ENV.GATEWAY_URL || 'http://127.0.0.1:9099';
export const TIMEOUT = `${(CFG.loadgen && CFG.loadgen.client_timeout_s) || 10}s`;

// A race asks whether a rule holds when everyone buys at once, not how fast: a request given up on after 10 s never reaches
// the rule. Race requests wait much longer; how long the answers took is reported beside the outcome.
export const RACE_TIMEOUT = `${(CFG.loadgen && CFG.loadgen.race_timeout_s) || 120}s`;

export const outcomes = new Counter('outcomes');            // tags: bucket, cls, svc, outcome
export const latency = new Trend('lat', true);              // tags: bucket, cls, svc, outcome
export const ordersCreated = new Counter('orders_created');
export const ordersPaid = new Counter('orders_paid');
// requests one journey made (one point per iteration, tag bucket): the report's mix gate needs their spread, not only
// their mean, because a bucket whose journeys vary in size (admin: 1 or 100 requests) is noisier than its mean suggests
export const journeyRequests = new Trend('journey_requests');
// A failed answer whose body names a database deadlock: the shopper saw it (deadlocks the engine retried show only in the
// database's own counter, dbsample.sh). tags: bucket, cls
export const deadlockAnswers = new Counter('deadlock_answers');
const DEADLOCK = /deadlock|\b40P01\b/i;
const NO_STOCK = /out.of.stock|insufficient.?stock|insufficient.?inventory|not enough (stock|inventory|items)|no longer available/i;
let _jn = 0, _jop = null;
// a journey with kinds of very different size (admin: a 1-request order list or a 20-request batch) names its kind, so
// calibration can weigh each kind's size by how often it is chosen instead of by the few journeys one probe completes
// counted when the kind is chosen, so kinds whose journeys outlast a step under overload are not under-counted
export const journeyOps = new Counter('journey_ops');
let _jb = null;
export function journeyOp(op) { _jop = op; journeyOps.add(1, { bucket: _jb, op }); }
// A one-time request a virtual user makes before its first journey of a kind (the admin's login). It is not part of the
// journey's size: how many there are depends on how many VUs k6 happens to use, which differs between a probe and a
// trial (Vendure's admin measured 1.5 requests per operation in the probe and 1.0 in the trials). The request is real and
// is timed like any other, under its own bucket.
export function outsideJourney(bucket, fn) {
  const b = _bucket, n = _jn; _bucket = bucket;
  try { return fn(); } finally { _bucket = b; _jn = n; }
}
export function journey(bucket, fn) { return (...a) => { _jn = 0; _jop = null; _jb = bucket; try { return fn(...a); } finally { journeyRequests.add(_jn, _jop ? { bucket, op: _jop } : { bucket }); } }; }

const LEAK = /Traceback \(most recent call last\)|\bat [\w.<>]+ \(?\/[^)]+\.(?:js|ts):\d+|SQLSTATE|syntax error at or near|PHP (?:Fatal|Warning|Notice)|Stack trace:|django\.db\.|QueryFailedError|psycopg/;

// Pure: does this request ask the engine to change something? Every GraphQL call is a POST, so its document decides.
export function isWrite(method, body) {
  if (method === 'GET' || method === 'HEAD') return false;
  const q = body && typeof body === 'object' ? body.query : null;
  return typeof q === 'string' ? /^\s*mutation\b/.test(q) : true;
}

// Pure: decide the outcome of one response. Exported for unit tests.
export function classify({ status, errorCode, headers = {}, body = '' }, { bucket, expect = [], bodyError = null }) {
  // k6 sets error_code 1400-1599 for plain HTTP 4xx/5xx; only other codes are network errors or timeouts
  if (!status || (errorCode && !(errorCode >= 1400 && errorCode < 1600))) return 'fail';
  const retry = headers['Retry-After'] || headers['retry-after'];
  if (status === 429 || (status === 503 && retry !== undefined)) return 'shed';
  if (bucket === 'fuzz' && LEAK.test(body || '')) return 'fail_leak';
  // a 5xx on hostile input with no internals in the body is an unhandled error, not a leak: Table D counts them apart
  if (status >= 500) return bucket === 'fuzz' ? 'fail_500' : 'fail';
  // fuzz: any 4xx is the correct answer. Elsewhere a 4xx the adapter did not declare is a functional error, reported on
  // its own (fail_4xx); the spec's true-failure rate stays 5xx + timeouts + network errors + dropped iterations.
  if (status >= 400) return bucket === 'fuzz' || expect.includes(status) || expect.includes('4xx') ? 'rejected' : 'fail_4xx';
  if (bodyError) return expect.includes('body') || bucket === 'fuzz' ? 'rejected' : 'fail_4xx';   // GraphQL errors / ErrorResult on a 200
  return 'ok';
}

let _adapter = null;
export function bindAdapter(a) { _adapter = a; }
let _bucket = 'none';
export function setBucket(b) { _bucket = b; }

// trail: the engine answers of one race attempt, so a loss can be told from an attempt that never raced
let _trail = null;
export function trailStart() { _trail = []; }
export function trailTake() { const t = _trail || []; _trail = null; return t; }
// a cart prepared in setup() lives in setup's cookie jar; the VUs that race it need that jar's cookies (session carts)
export function jarSnapshot() {
  const c = http.cookieJar().cookiesForURL(BASE + '/'); const out = {};
  for (const k of Object.keys(c)) out[k] = c[k][0];
  return out;
}
export function jarRestore(snap) {
  const j = http.cookieJar(); j.clear(BASE);
  for (const [k, v] of Object.entries(snap || {})) j.set(BASE, k, v, { path: '/' });
}

// call(): every engine request goes through here. opts: {cls, svc, headers, expect, json(bool), bucket}
export function call(method, url, body, opts = {}) {
  const bucket = opts.bucket || _bucket, svc = opts.svc || 'internal', cls = opts.cls || 'unknown';
  const headers = Object.assign({ 'Content-Type': 'application/json', 'X-Forwarded-For': xff() }, opts.headers || {});
  const payload = body === null || body === undefined ? null : (typeof body === 'string' ? body : JSON.stringify(body));
  const tags = { bucket, cls, svc };
  const res = http.request(method, url.startsWith('http') ? url : BASE + url, payload, { headers, tags, timeout: opts.timeout || (bucket === 'race' ? RACE_TIMEOUT : TIMEOUT), redirects: 0 });
  let json = null;
  if (res.body && opts.json !== false) { try { json = JSON.parse(res.body); } catch (e) { json = null; } }
  const be = _adapter && _adapter.bodyError && json ? _adapter.bodyError(json, res) : null;
  let refused = false;   // true only when opts.refusal declared this answer a business refusal (races.js: a lost race)
  let outcome = classify({ status: res.status, errorCode: res.error_code, headers: res.headers, body: res.body }, { bucket, expect: opts.expect || [], bodyError: be });
  // opts.refusal(res, json, bodyError): a 4xx, or an error in a 200 body (GraphQL), that the adapter recognises by its
  // code or message as a business refusal (out of stock, coupon used up), or returns 'engine' for an engine failure that
  // GraphQL reports with HTTP 200 (an internal server error). A status or "there is an error" alone cannot
  // tell it from a malformed request or a lost session, which must stay an error (races.js counts it as never raced).
  if (opts.refusal && outcome !== 'shed' && ((res.status >= 400 && res.status < 500) || (be && res.status < 400)))
    { const v = opts.refusal(res, json, be); outcome = v === 'engine' ? 'fail' : v ? 'rejected' : 'fail_4xx'; refused = v === true; }   // 'engine': the engine failed (a GraphQL internal error on a 200)
  const t = { bucket, cls, svc, outcome, rw: isWrite(method, body) ? 'w' : 'r' };
  const text = outcome === 'ok' ? '' : String(res.body || '');
  if (text && DEADLOCK.test(text)) deadlockAnswers.add(1, { bucket, cls });
  outcomes.add(1, t); _jn += 1;
  if (_trail && svc === 'internal') _trail.push({ cls, status: res.status, outcome, refused, noStock: NO_STOCK.test(text), path: __ENV.DEBUG ? `${method} ${url.split('?')[0]}` : undefined, body: __ENV.DEBUG ? String(res.body).slice(0, 300) : undefined });
  latency.add(res.timings.duration, t);
  if (outcome !== 'ok' && __ENV.DEBUG) console.warn(`[${outcome}] ${cls} ${method} ${url} -> ${res.status} ${String(res.body).slice(0, 300)}`);
  return { res, json, outcome, ok: outcome === 'ok', bodyError: be };
}

// --- samplers (deterministic per VU+iteration when SEED set) ---
let _s = (Number(__ENV.SEED || 42) ^ ((__VU || 0) * 2654435761)) >>> 0;
export function rnd() { _s = (_s + 0x6d2b79f5) >>> 0; let t = _s; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }
// restart the sampler: a journey seeded by its own number draws the same choices on every engine, whichever VU runs it
export function reseed(...parts) { let h = 2166136261; for (const p of parts) { h = Math.imul(h ^ Number(p), 16777619); h ^= h >>> 15; } _s = h >>> 0; }
export function pick(a) { return a[Math.floor(rnd() * a.length)]; }
export function chance(p) { return rnd() < p; }
export function zipfSampler(n, s) {
  const cum = new Float64Array(n); let t = 0;
  for (let k = 0; k < n; k++) { t += 1 / Math.pow(k + 1, s); cum[k] = t; }
  return () => { const u = rnd() * t; let lo = 0, hi = n - 1; while (lo < hi) { const m = (lo + hi) >> 1; if (cum[m] < u) lo = m + 1; else hi = m; } return lo; };
}
// 10.64.0.0/12 pool: one stable address per VU, so per-IP limits see many shoppers, as in production
let _xff = null;
export function setXff(a) { _xff = a; }   // a race cart keeps the address of the shopper who built it (races.js)
export function xff() { if (_xff) return _xff; const v = (__VU || 1) * 7919; return `10.${64 + ((v >> 16) & 15)}.${(v >> 8) & 255}.${(v & 255) || 1}`; }
export function uid() { return `${__VU}-${typeof __ITER === "undefined" ? "s" : __ITER}-${Date.now()}-${Math.floor(rnd() * 1e9)}`; }
