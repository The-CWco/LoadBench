# Smoke results (unreviewed, not for publication)

Smoke-size dataset (scale 0.05), one host, cgroup tier A, short plateaus. These check that each adapter and the harness
work end to end; they are not benchmark results. Each folder holds the raw per-run files (`metrics.json`, `gates.json`,
`invariants.json`, collectors, logs) and a `report/REPORT.md` rendered by `scripts/report.py`. Handles files (which
held admin credentials) were left out.

- `saleor-smoke/raw-artifacts`: the charged-but-unordered checkout (a harness bug, fixed) and the nested-query 500.
- `vendure-smoke/race-verification`: the oversell and single-use-coupon findings, reproduced by hand.
- `admin-fixed-check`: the same admin operations per minute on Saleor, Medusa and Vendure (not gated). EverShop's run is in `evershop-smoke/evershop-a-knee-admin_fixed-...`.
- `evershop-smoke/race-verification`: the oversell, double-order and single-use-coupon findings, reproduced by hand.

## Race runs: corrections (Dec 26)

After the code review on Dec 26, all six engines' races were run again (`*-smoke/races-dec26-review`, all valid): an
answer the adapter only expects (`expect: [400]`) no longer counts as a lost race unless its refusal matcher declares
it, WooCommerce's matcher reads the error's code and message rather than the echoed cart, Saleor's "not found" counts
only for a double submit's second tab, and the double capture's shopper return now carries the gateway's confirm
answer (before, Cartwright refused every such return for missing payment details). Each engine's `engine.yaml` lists
both runs.

The race runs committed before Dec 26 recorded every attempt that did not get an order as "lost", so a scenario that
never ran looked like a clean result. Judged by the Dec 26 rules (each attempt gets a verdict; a run is invalid when a
scenario did not really run), they show:

- `cartwright-smoke/cartwright-a-knee-races-t1-20261225T191550Z`: double submit never ran (all 100 checkouts got 404:
  the carts' session cookies stayed in `setup()`), and the restock never happened (the adapter threw looking up the race
  product). Its "no cart that became two orders" was not tested by this run; the hand verification in
  `cartwright-smoke/race-verification` did test it.
- `evershop-smoke/evershop-a-knee-races-t1-20261224T222428Z` and `dec25-rerun`: double capture never ran (no cart came
  out of setup with a payment intent, and the scenario recorded nothing).
- `woocommerce-smoke/woocommerce-a-knee-races-t1-20261225T164053Z`: 116 of 200 last-unit buyers and 9 of 100 coupon
  buyers never got a cart (200 carts built at the same instant timed out).
- `vendure-smoke/vd-races1`: 96 of 200 last-unit buyers never got a cart; 43 of 50 double captures ended in an error.

The `races-dec26/` folder in each engine's directory holds the rerun under the Dec 26 rules; each one is valid. The
findings in `engines/*/engine.yaml` (findings_from_races) now rest on those reruns and on the hand verifications.
