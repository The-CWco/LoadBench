# Tuning: what differs from each engine's defaults

Rule: every engine gets one application process per CPU of the tier where its vendor supports that, a database on the
shared config, and memory limits that fit the host. A setting is changed only for a reason seen in a run or written in the
vendor's documentation. Nothing here changes an engine's code, checkout logic or safety behaviour.

| Engine | Setting | Why |
|---|---|---|
| all | race requests wait 120 s (the load test keeps 10 s) | a request given up on before the engine answers never tests the rule; how long answers took is reported |
| Cartwright | gunicorn workers and Celery concurrency = tier CPUs | one process per CPU |
| Medusa | `--cluster` and `--servers` = tier CPUs, separate worker | Medusa's cluster and worker modes |
| Saleor | uvicorn workers and Celery concurrency = tier CPUs; PostgreSQL `max_connections` 500 | ran out of connections at 200 under the races |
| Vendure | server processes = tier CPUs; `RedisCachePlugin` | Vendure's horizontal-scaling guide. `DefaultCachePlugin` deadlocked the database pool under the races |
| WooCommerce | Apache `MaxRequestWorkers` 32 | 150 workers do not fit beside MySQL; MySQL was OOM-killed at 2 GB |
| EverShop | none | one web process; `evershop start` has no multi-process mode |
