// Closed-model race waves. Each VU prepares, waits at a gateway barrier, then fires in the same instant.
import http from 'k6/http';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';
import { CFG, H, GW, BASE, call, bindAdapter, setBucket, pick, uid, trailStart, trailTake, jarSnapshot, jarRestore, setXff } from './lib/core.js';

const raceOut = new Counter('race_outcomes');   // tags: race, result
const raceTime = new Trend('race_attempt_ms');   // tags: race; checkout started -> verdict, however long it took
const raceErr = new Counter('race_errors');      // tags: race, detail: what kept an attempt from racing (report.py judges these)

// One attempt's result. won: it got an order. lost: the engine refused it with an answer the adapter declares (out of
// stock, coupon used up) through its refusal matcher; a status the adapter only expects (expect: [400]) is not a
// declaration, so it counts as never raced. shed: refused under load (429, 503 + Retry-After). engine_error: a 5xx or a timeout, a finding
// about the engine. adapter_error: an undeclared 4xx (a wrong route, a lost session) or no answer at all: the attempt
// never raced, which says nothing about the engine and makes the run invalid past a small share (report.py).
function verdict(race, won, trail) {
  if (won) return 'won';
  const bad = trail.filter((x) => x.outcome !== 'ok');
  const last = bad[bad.length - 1];
  const v = !last ? 'adapter_error' : last.outcome === 'rejected' ? (last.refused ? 'lost' : 'adapter_error') : last.outcome === 'shed' ? 'shed' : last.outcome === 'fail_4xx' ? 'adapter_error' : 'engine_error';
  if (v === 'adapter_error' || v === 'engine_error') raceErr.add(1, { race, detail: last ? `${last.cls} ${last.status || last.outcome}${last.outcome === 'rejected' ? ' undeclared' : ''}` : 'no order and no refusal' });
  if (!last && __ENV.DEBUG && trail.length) { const x = trail[trail.length - 1]; console.warn(`[race ${race}] no order and no refusal; last answer ${x.path} -> ${x.status} ${x.body}`); }
  return v;
}
// every scenario body runs here: a thrown error is recorded (and logged), not lost as a silent k6 iteration error
function guarded(race, fn) {
  return (d) => {
    setBucket('race');
    try { fn(d); } catch (e) {
      raceOut.add(1, { race, result: 'script_error' }); raceErr.add(1, { race, detail: `script: ${String(e && e.message || e).slice(0, 80)}` });
      console.error(`race ${race}: ${e && e.message || e}`);
    }
  };
}

export function suite(A) {
  bindAdapter(A);
  const R = CFG.races; const gap = Number(__ENV.RACE_GAP_S || (CFG.protocol && CFG.protocol.race_gap_s) || 450);
  const sc = {}; let t = 0;
  for (const [name, n] of [['last_units', R.last_units.vus], ['single_use_coupon', R.single_use_coupon.vus], ['double_submit', R.double_submit.vus * 2], ['double_capture', R.double_capture.vus], ['restock_vs_buy', R.restock_vs_buy.vus + 1]]) {
    sc[name] = { executor: 'per-vu-iterations', exec: name, vus: n, iterations: 1, maxDuration: `${gap - 10}s`, startTime: `${t}s`, tags: { race: name } };
    t += gap;
  }
  const options = { scenarios: sc, setupTimeout: `${Number(__ENV.RACE_SETUP_S || 1500)}s`, summaryTrendStats: ['p(50)', 'p(95)', 'p(99)', 'max'] };
  const ctx = () => (A.ctx ? A.ctx() : {});
  const wait = (name, parties) => call('POST', `${GW}/v1/barrier/${name}-${__ENV.RUN_ID || 'r'}`, { parties, timeout_ms: 90000 }, { cls: 'barrier', svc: 'gateway', timeout: '100s' });
  const normal = () => { const h = H(); return pick(h.products[Math.floor(Math.random() * 50)].variants); };

  function prep(variant, coupon, n) {
    trailStart();
    const cart = prep0(variant, coupon, n); const t = trailTake();
    if (!cart) { const b = t.filter((x) => x.outcome !== 'ok').pop(); prepWhy = b ? `prep ${b.cls} ${b.status || b.outcome}` : 'prep: adapter returned nothing'; }
    return cart;
  }
  let prepWhy = '';
  function prepFailed(race, why) { raceOut.add(1, { race, result: 'prep_failed' }); raceErr.add(1, { race, detail: why || prepWhy || 'prep failed' }); }
  function prep0(variant, coupon, n) {
    const c = ctx(); const cu = H().customers[n % H().customers.length];
    let cart = A.cartCreate(c); if (!cart) return null;
    let r = A.cartAdd(c, cart, variant, 1); if (!r) return null; if (r.cart) cart = r.cart;
    r = A.setAddress(c, cart, cu); if (!r) return null; if (r.cart) cart = r.cart;
    r = A.shippingQuote(c, cart); if (!r) return null; if (r.cart) cart = r.cart;
    if (coupon) { r = A.applyCoupon(c, cart, coupon); if (r && r.cart) cart = r.cart; }
    return cart;
  }
  function pay(cart, pay) {
    if (!pay || !pay.intentId) return null;
    let r = call('POST', `${GW}/v1/intents/${pay.intentId}/confirm`, {}, { cls: 'payment_gateway', svc: 'gateway' });
    if (r.res.status === 500) r = call('POST', `${GW}/v1/intents/${pay.intentId}/confirm`, {}, { cls: 'payment_gateway', svc: 'gateway' });
    return A.afterConfirm ? A.afterConfirm(ctx(), cart, pay, r.json) : pay;
  }

  function setup() {
    // Every racing cart is built here, one after another, before any wave: building 200 carts at the same instant is
    // a load burst on cart creation (WooCommerce timed out on most of them), not the race, which is the checkout at the
    // barrier. Each cart keeps the cookies of its own session (a session cart, as on Cartwright, lives in the cookie
    // jar, which setup() does not share with the VUs). A slot holds why when its prep failed.
    const h = H(); const ds = [], dc = [];
    // each cart is built by its own shopper address, as the VUs would have (per-address limits see many shoppers), and
    // the VU that races it uses that address
    let nSlot = 0;
    const slot = (variant, coupon) => {
      nSlot += 1; const ip = `10.79.${(nSlot >> 8) & 255}.${nSlot & 255}`; setXff(ip);
      const c = prep(variant, coupon, nSlot); return c ? { cart: c, jar: jarSnapshot(), ip } : { why: prepWhy };
    };
    const lu = []; for (let i = 0; i < R.last_units.vus; i++) lu.push(slot(h.race[0]));
    const su = []; for (let i = 0; i < R.single_use_coupon.vus; i++) su.push(slot(normal(), h.coupons.single[0]));
    const rb = []; for (let i = 0; i < R.restock_vs_buy.vus; i++) rb.push(slot(h.race[1]));
    for (let i = 0; i < R.double_submit.vus; i++) ds.push(slot(normal()));
    for (let i = 0; i < R.double_capture.vus; i++) {
      const ip = `10.78.${((i + 1) >> 8) & 255}.${(i + 1) & 255}`; setXff(ip);
      const c = prep(normal(), undefined, nSlot + 1 + i); let p = null;
      if (c) { trailStart(); p = A.checkout(ctx(), c); const t = trailTake().filter((x) => x.outcome !== 'ok').pop(); if (!(p && p.intentId)) prepWhy = t ? `checkout ${t.cls} ${t.status || t.outcome}` : 'checkout gave no payment intent'; }
      dc.push(c && p && p.intentId ? { cart: c, pay: p, jar: jarSnapshot(), ip } : { why: prepWhy });
    }
    setXff(null);
    return { lu, su, rb, ds, dc, race_variant: h.race[0], restock_variant: h.race[1], single: h.coupons.single[0] };
  }

  // checkout and pay one prepared cart; the verdict comes from the engine's answers on the way
  function attempt(race, cart) {
    trailStart(); const t0 = Date.now();
    const p = A.checkout(ctx(), cart); const r = pay(cart, p);
    raceTime.add(Date.now() - t0, { race });
    raceOut.add(1, { race, result: verdict(race, Boolean((r && r.orderRef) || (p && p.orderRef)), trailTake()) });
  }
  // a VU takes its prepared cart and session, waits at the barrier, then checks out with all the others at once
  function race(name, x, parties) {
    wait(name, parties);
    if (!x || !x.cart) return prepFailed(name, x ? x.why : 'no cart for this VU');
    jarRestore(x.jar); setXff(x.ip);
    attempt(name, x.cart);
  }
  function last_units(d) { race('last_units', d.lu[exec.scenario.iterationInTest], R.last_units.vus); }
  function single_use_coupon(d) { race('single_use_coupon', d.su[exec.scenario.iterationInTest], R.single_use_coupon.vus); }
  function double_submit(d) {
    // exactly two VUs per cart: both submit the same cart in the same session (so the same Idempotency-Key, where the
    // adapter derives it from the cart) at the same instant
    race('double_submit', d.ds[Math.floor(exec.scenario.iterationInTest / 2)], R.double_submit.vus * 2);
  }
  function double_capture(d) {
    const x = d.dc[exec.scenario.iterationInTest];
    wait('double_capture', R.double_capture.vus);
    if (!x || !x.cart) return prepFailed('double_capture', x ? x.why : 'no cart for this VU');
    jarRestore(x.jar); setXff(x.ip);
    const u = `${GW}/v1/intents/${x.pay.intentId}/confirm`;
    const cf = http.batch([['POST', u, '{}', { tags: { cls: 'payment_gateway', svc: 'gateway', bucket: 'race' } }], ['POST', u, '{}', { tags: { cls: 'payment_gateway', svc: 'gateway', bucket: 'race' } }]]);
    // the shopper's return carries the confirm answer the gateway gave (Cartwright's verify needs its client secret;
    // without it every return was refused as "payment details are required" and only the webhook path was exercised)
    let confirm = null;
    for (const c of cf) { if (c.status === 200) { try { confirm = c.json(); break; } catch (e) { /* not JSON */ } } }
    call('POST', `${GW}/v1/admin/redeliver`, { intent_id: x.pay.intentId, copies: 5 }, { cls: 'webhook_trigger', svc: 'gateway' });
    trailStart();
    const r = A.afterConfirm ? A.afterConfirm(ctx(), x.cart, x.pay, confirm || { status: 'succeeded' }) : x.pay;
    const v = verdict('double_capture', Boolean((r && r.orderRef) || x.pay.orderRef || !A.afterConfirm), trailTake());
    raceOut.add(1, { race: 'double_capture', result: v === 'won' ? 'done' : v });
  }
  // an admin restocks a hot, nearly sold-out item at the same instant buyers check it out: no negative stock, and
  // no more units sold than were ever on the shelf (initial + the restock), with the restock in the stock ledger
  function restock_vs_buy(d) {
    const n = R.restock_vs_buy.vus + 1;
    if (exec.scenario.iterationInTest === 0) {
      const ad = A.adminLogin(ctx());
      wait('restock_vs_buy', n);
      if (!ad) { raceOut.add(1, { race: 'restock_vs_buy', result: 'restock_failed' }); raceErr.add(1, { race: 'restock_vs_buy', detail: 'admin login failed' }); return; }
      const r = A.adminBulkStock(ctx(), ad, [d.restock_variant], R.restock_vs_buy.restock_to);
      const ok = r && r.ok !== false;
      raceOut.add(1, { race: 'restock_vs_buy', result: ok ? 'restocked' : 'restock_failed' });
      if (!ok) raceErr.add(1, { race: 'restock_vs_buy', detail: r && r.res ? `restock ${r.res.status}` : 'restock returned nothing' });
      return;
    }
    race('restock_vs_buy', d.rb[exec.scenario.iterationInTest - 1], n);
  }
  return { options, setup, last_units: guarded('last_units', last_units), single_use_coupon: guarded('single_use_coupon', single_use_coupon),
    double_submit: guarded('double_submit', double_submit), double_capture: guarded('double_capture', double_capture),
    restock_vs_buy: guarded('restock_vs_buy', restock_vs_buy) };
}
