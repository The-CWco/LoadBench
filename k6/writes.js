// Write-only load: no browsing, no logins, no cart reads. Shoppers arrive at a set rate (open model) and either build and
// edit a cart or place and pay an order; the rate climbs until the engine no longer keeps up. Questions: how many orders and
// writes a second does an engine take before it slows down or fails, and do checkouts that share products deadlock.
//
// Every cart holds several different products in random order, half of them from a few best sellers. An engine that locks
// stock rows in the order of the cart's lines deadlocks when two such carts meet; one that sorts them does not.
// Shopper number n has the same cart, address and coupon on every engine: choices are seeded by n, not by the VU.
import exec from 'k6/execution';
import { Counter } from 'k6/metrics';
import { CFG, H, GW, call, bindAdapter, setBucket, setXff, rnd, pick, chance, reseed, zipfSampler, trailStart, trailTake, journey } from './lib/core.js';
import { writeScenarios } from './lib/scenarios.js';

// how each order attempt ended. tags: result = placed | no_stock | refused | shed | failed
const orderResults = new Counter('order_results');

// Pure: lines for one cart. Best sellers come up more often, so drawing without replacement tends to draw them first; the
// shuffle removes that, or most carts would list the hot rows in the same order and hide unsorted locking.
export function cartLines(W, products, zipf, R = { rnd, pick, chance }) {
  const n = W.lines[0] + Math.floor(R.rnd() * (W.lines[1] - W.lines[0] + 1));
  const seen = {}, out = [];
  for (let k = 0; k < 200 && out.length < n; k++) {
    const hot = R.chance(W.hot_share); const i = hot ? Math.floor(R.rnd() * W.hot_products) : zipf();
    if (seen[i]) continue;
    seen[i] = true; const p = products[i];
    out.push({ v: hot ? p.variants[0] : R.pick(p.variants), qty: 1 + Math.floor(R.rnd() * W.max_qty) });
  }
  for (let i = out.length - 1; i > 0; i--) { const j = Math.floor(R.rnd() * (i + 1)); [out[i], out[j]] = [out[j], out[i]]; }
  return out;
}

// Pure: what stopped an order, from the engine's answers on the way. Out of stock is the shop's answer, never saturation.
export function orderResult(placed, trail) {
  if (placed) return 'placed';
  const last = trail.filter((x) => x.outcome !== 'ok').pop();
  if (!last) return 'failed';
  return last.noStock ? 'no_stock' : last.refused ? 'refused' : last.outcome === 'shed' ? 'shed' : 'failed';
}

export const suite = (A) => build(A, CFG.writes.cart_share);

export function build(A, cartShare) {
  bindAdapter(A);
  const W = CFG.writes;
  const options = { scenarios: writeScenarios(CFG, __ENV, cartShare), summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
    systemTags: ['status', 'method', 'scenario', 'error_code'] };
  const ctx = () => (A.ctx ? A.ctx() : {});
  let zipf = null;
  function shopper(kind) {
    const h = H(), n = exec.scenario.iterationInTest;
    reseed(__ENV.SEED || 42, kind, n);
    // a new guest comes from a new address: engines that limit requests per address see many shoppers, as in production
    setXff(`10.${128 + kind * 64 + ((n >> 16) & 63)}.${(n >> 8) & 255}.${n & 255}`);
    if (!zipf) zipf = zipfSampler(h.products.length - (h.admin_pool_size || 0), CFG.zipf_s);
    return { lines: cartLines(W, h.products, zipf), customer: pick(h.customers), coupon: chance(W.coupon) ? pick(h.coupons.multi) : null };
  }
  // one request per product, as a shopper adds them; returns {cart, lines} or null when the engine did not take one
  function fill(c, s) {
    let cart = A.cartCreate(c); if (!cart) return null;
    const lines = [];
    for (const l of s.lines) { const r = A.cartAdd(c, cart, l.v, l.qty); if (!r) return null; if (r.cart) cart = r.cart; lines.push(r.line); }
    return { cart, lines };
  }

  function cart() {
    setBucket('cart');
    const c = ctx(), s = shopper(0), f = fill(c, s); if (!f) return;
    const r = A.cartUpdate(c, f.cart, f.lines[0], 3); if (!r) return;
    A.cartRemove(c, r.cart || f.cart, f.lines[1]);
  }

  function confirmAtGateway(id) {   // the shopper on the gateway's page; once more on a 500, with the same intent
    const go = () => call('POST', `${GW}/v1/intents/${id}/confirm`, {}, { cls: 'payment_gateway', svc: 'gateway' });
    let r = go(); if (r.res.status === 500) r = go();
    return r.json || { id, status: 'unknown' };
  }
  function order(c, s) {
    const f = fill(c, s); if (!f) return false;
    let k = f.cart, r = A.setAddress(c, k, s.customer); if (!r) return false; if (r.cart) k = r.cart;
    r = A.shippingQuote(c, k); if (!r) return false; if (r.cart) k = r.cart;
    if (s.coupon) { r = A.applyCoupon(c, k, s.coupon); if (r && r.cart) k = r.cart; }
    const p = A.checkout(c, k); if (!p || !p.intentId) return false;
    const g = confirmAtGateway(p.intentId);
    const a = A.afterConfirm ? A.afterConfirm(c, k, p, g) : p;
    return Boolean((a && a.orderRef) || p.orderRef);
  }
  function checkout() {
    setBucket('checkout');
    const s = shopper(1); trailStart();
    let placed = false;
    try { placed = order(ctx(), s); } finally { orderResults.add(1, { result: orderResult(placed, trailTake()) }); }
  }
  return { options, cart: journey('cart', cart), checkout: journey('checkout', checkout) };
}
