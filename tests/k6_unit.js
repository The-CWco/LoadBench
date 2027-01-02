// k6 run tests/k6_unit.js  — unit tests for classification and scenario building, inside the k6 runtime.
import { check, fail } from 'k6';
import { classify, isWrite, reseed, rnd, zipfSampler } from '../k6/lib/core.js';
import { funnelScenarios, ladderStages, writeScenarios } from '../k6/lib/scenarios.js';
import { cartLines, orderResult } from '../k6/writes.js';
export const options = { iterations: 1, vus: 1, thresholds: { checks: ['rate==1'] } };
const cfg = JSON.parse(open(__ENV.BENCH_JSON));
export default function () {
  const C = (r, ctx) => classify(r, ctx);
  check(null, {
    '2xx ok': () => C({ status: 200 }, { bucket: 'browse' }) === 'ok',
    'k6 http error code is not a network error': () => C({ status: 404, errorCode: 1404 }, { bucket: 'fuzz' }) === 'rejected',
    'timeout is fail': () => C({ status: 0, errorCode: 1050 }, { bucket: 'browse' }) === 'fail',
    'dial error is fail': () => C({ status: 0, errorCode: 1212 }, { bucket: 'cart' }) === 'fail',
    '429 shed': () => C({ status: 429 }, { bucket: 'browse' }) === 'shed',
    '503 + Retry-After shed': () => C({ status: 503, headers: { 'Retry-After': '1' } }, { bucket: 'browse' }) === 'shed',
    '503 without Retry-After fail': () => C({ status: 503, headers: {} }, { bucket: 'browse' }) === 'fail',
    'fuzz 5xx without internals is fail_500': () => C({ status: 500 }, { bucket: 'fuzz' }) === 'fail_500',
    'fuzz 5xx with a stack trace is a leak': () => C({ status: 500, body: 'Traceback (most recent call last):' }, { bucket: 'fuzz' }) === 'fail_leak',
    'fuzz stack trace on 400 is a leak': () => C({ status: 400, body: 'Error\n    at f (/app/x.js:10:3)' }, { bucket: 'fuzz' }) === 'fail_leak',
    'fuzz SQL text is a leak': () => C({ status: 200, body: 'ERROR: syntax error at or near "OR"' }, { bucket: 'fuzz' }) === 'fail_leak',
    'undeclared 4xx is functional error': () => C({ status: 409 }, { bucket: 'checkout' }) === 'fail_4xx',
    'declared 4xx is rejected': () => C({ status: 409 }, { bucket: 'checkout', expect: [409] }) === 'rejected',
    'GraphQL error on 200 is functional error': () => C({ status: 200 }, { bucket: 'cart', bodyError: 'x' }) === 'fail_4xx',
    '5xx elsewhere fail': () => C({ status: 502 }, { bucket: 'checkout' }) === 'fail',
  });
  const sc = funnelScenarios(cfg, { LADDER: '100,200', PLATEAU_S: '300', WARMUP_S: '120' });
  const total = (b) => sc[b].stages[sc[b].stages.length - 1].target / 3600;
  let sum = 0; for (const b of Object.keys(cfg.mix)) sum += total(b);
  check(sc, {
    'one scenario per bucket': () => Object.keys(sc).length === Object.keys(cfg.mix).length,
    'bucket rates sum to the total': () => Math.abs(sum - 200) < 0.5,
    'browse is 58 %': () => Math.abs(total('browse') - 116) < 0.1,
    'integer rates': () => Object.values(sc).every((s) => s.stages.every((x) => Number.isInteger(x.target))),
    'warmup + 2 plateaus with ramps': () => sc.browse.stages.length === 6,
  });
  const cal = funnelScenarios(cfg, { LADDER: '100', PLATEAU_S: '300', WARMUP_S: '0' }, { checkout: 2 });
  check(cal, { 'calibration halves iteration rate': () => cal.checkout.stages[1].target === 14400 });
  // admin: 0.02 x 12 req/s / 60 requests an operation = 14.4 operations an hour; per minute this rounded up to 60
  const slow = funnelScenarios(cfg, { LADDER: '12', PLATEAU_S: '300', WARMUP_S: '0' }, { admin: 60 });
  check(slow, { 'a large journey keeps its low rate': () => slow.admin.stages[1].target === 14 && slow.admin.timeUnit === '1h' });
  const st = funnelScenarios(cfg, { LADDER: '50', PLATEAU_S: '60', WARMUP_S: '0', BUCKETS: 'fuzz', STANDALONE: '1' });
  const ws = writeScenarios(cfg, { LADDER: '10,20', PLATEAU_S: '60', WARMUP_S: '0' }, 0.8), os = writeScenarios(cfg, { LADDER: '20', PLATEAU_S: '60', WARMUP_S: '0' }, 0);
  check(null, {
    'writes: rates are shoppers a second, split into carts and orders': () => ws.cart.stages[3].target === 16 * 3600 && ws.checkout.stages[3].target === 4 * 3600,
    'orders: every shopper orders': () => Object.keys(os).join() === 'checkout' && os.checkout.stages[1].target === 20 * 3600,
    'a GET is a read': () => !isWrite('GET', null), 'a REST POST is a write': () => isWrite('POST', { sku: 1 }) && isWrite('DELETE', null),
    'a GraphQL query is a read, a mutation a write': () => !isWrite('POST', { query: 'query { a }' }) && !isWrite('POST', { query: '{ a }' }) && isWrite('POST', { query: ' mutation A { a }' }),
    'order result: stock, refusal, failure told apart': () => orderResult(false, [{ outcome: 'fail_4xx', noStock: true }]) === 'no_stock' && orderResult(false, [{ outcome: 'rejected', refused: true }]) === 'refused'
      && orderResult(false, [{ outcome: 'fail' }]) === 'failed' && orderResult(false, []) === 'failed' && orderResult(true, [{ outcome: 'fail' }]) === 'placed',
  });
  // carts: same number, same cart; several different products; the same two best sellers appear in both orders about equally
  const products = Array.from({ length: 1900 }, (_, i) => ({ id: i, variants: [0, 1, 2].map((j) => ({ sku: `${i}-${j}` })) })), zipf = zipfSampler(1900, cfg.zipf_s);
  const cartNo = (n) => { reseed(1, 1, n); return cartLines(cfg.writes, products, zipf).map((l) => l.v.sku); };
  const carts = Array.from({ length: 4000 }, (_, n) => cartNo(n)); let ab = 0, ba = 0, hot = 0, all = 0;
  const top = (s) => Number(s.split('-')[0]) < cfg.writes.hot_products;
  for (const c of carts) { const h = c.filter(top); all += c.length; hot += h.length; for (let i = 0; i < h.length; i++) for (let j = i + 1; j < h.length; j++) { if (parseInt(h[i]) < parseInt(h[j])) ab++; else ba++; } }
  check(null, {
    'cart n is the same every time': () => cartNo(7).join() === carts[7].join() && carts[7].join() !== carts[8].join(),
    'a cart has 2 to 5 different products': () => carts.every((c) => c.length >= 2 && c.length <= 5 && new Set(c.map((s) => s.split('-')[0])).size === c.length) && [2, 3, 4, 5].every((k) => carts.some((c) => c.length === k)),
    'best sellers come in both orders equally often': () => ab > 1000 && Math.abs(ab - ba) / (ab + ba) < 0.06,
    'at least half the lines are best sellers': () => hot / all >= 0.45,
  });
  check(st, { 'standalone bucket takes the whole rate': () => st.fuzz.stages[1].target === 180000 && Object.keys(st).length === 1 });
}
