# Published results, campaign of 31 December 2026 / 1 January 2027

[REPORT.md](REPORT.md) is the report. `runs/` holds the summary files of the 28 measured runs. The full raw files (per
request samples, resource samples, gateway events, orders) are on the branch `raw/2027-01-01`, so every figure can be
recomputed: `python3 scripts/report.py run <run dir>` for one run, `python3 scripts/report.py aggregate <runs> <out>` for
the report.

## The machine

**One virtual machine** ran the engine, the database, the payment gateway and the load generator: Azure Standard_D4s_v4
(Intel Xeon Platinum 8370C, 4 vCPU = 2 physical cores with 2 threads each), 128 GB premium SSD, Ubuntu 24.04, Docker 29.1.

| Part | CPUs | Memory limit |
|---|---|---|
| Engine under test (app, workers, database, cache) | 0 and 1: one physical core, both threads | 4 GB (tier C); 2 GB (Cartwright's tier A run) |
| Mock payment gateway | 2 | see `bench.yaml` |
| Load generator (k6) | 3 | see `bench.yaml` |

## Why one machine does not decide these results, and where it limits them

Measured over the load steps that met the latency target:

- the load generator used on average at most 7 % of its core (peak 51 %), the gateway under 1 % (peak under 2 %);
- CPU time stolen by the hypervisor was 0 % in every run;
- a run is rejected if the generator goes over 80 % CPU for more than 10 s; none of the 28 was.

What it does **not** show:

- Gateway and generator share the second physical core, and all three share memory bandwidth, page cache and the disk.
- Requests cross loopback (about 0.07 ms), and the app and database are co-located. Real deployments add network latency.
- These are not production capacity figures. Use them to compare the engines with each other on this box.
- Load steps are coarse (for example 8 then 12 req/s), so engines with the same figure are not proven equal.
- One campaign on one machine: three trials show run-to-run spread, not machine-to-machine spread.

The harness also has a three-host topology (`TOPOLOGY=vm`). **It was not used or validated here.**

## Notes per engine

- **Settings changed from defaults:** [docs/TUNING.md](../../docs/TUNING.md). Rate limiters are off where an engine allows
  it; EverShop's cannot be switched off. Cartwright's catalogue circuit breaker stays on (it refused nothing on the steps
  that met the target).
- **Medusa** held 12 req/s in two of three trials; the report gives 8, which all three held.
- **WooCommerce** passed 8 req/s in all three trials, but in one it missed the p95 target at the 6 req/s step by 19 ms, so
  the report's rule gives it no knee. It was run after the other five, on a harness commit (`52b66ad`, theirs `822e721`)
  that differs in how an engine that misses the target is calibrated.
- **Race findings** for EverShop, WooCommerce and Vendure were first checked by hand with plain HTTP requests, on smaller
  test data: [verification/](../../verification). Saleor's were not.

## What was left out or redacted

Calibration probes and adapter contract checks (they are not measurements). Container logs and per-run handle files, which
hold the generated test passwords and keys. The mock gateway's payment client secrets and k6's session tokens are redacted.
`scripts/publish.py` does this and fails if any generated credential survives. The test data is synthetic.
