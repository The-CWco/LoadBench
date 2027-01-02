#!/usr/bin/env bash
# Plants one real deadlock in a throwaway PostgreSQL and a throwaway MySQL, and checks that the sampler and the log reader
# the write-only load relies on see it: two transactions lock the same two stock rows in opposite orders. ~40 s.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd); T=$(mktemp -d); export ROOT; fail=0
PGI=$(sed -n 's/^ *image: \(postgres:.*\)/\1/p' "$ROOT/engines/medusa/compose.yml"); MYI=$(sed -n 's/^ *image: \(mysql:.*\)/\1/p' "$ROOT/engines/woocommerce/compose.yml")
cleanup() { docker rm -fv bench-dl-pg bench-dl-my >/dev/null 2>&1; rm -rf "$T"; }; trap cleanup EXIT
. "$ROOT/scripts/topology.sh"; TOPOLOGY=local
docker run -d --name bench-dl-pg -e POSTGRES_HOST_AUTH_METHOD=trust "$PGI" >/dev/null
docker run -d --name bench-dl-my -e MYSQL_ROOT_PASSWORD=x -e MYSQL_DATABASE=shop "$MYI" >/dev/null
pg() { docker exec -i bench-dl-pg psql -X -q -h 127.0.0.1 -U postgres postgres; }
my() { docker exec -i -e MYSQL_PWD=x bench-dl-my mysql -N -B -h 127.0.0.1 -uroot shop; }
db_mysql() { my; }
up() { for _ in $(seq 90); do echo "select 1;" | "$1" >/dev/null 2>&1 && return 0; sleep 1; done; echo "FAIL $1 did not start"; exit 1; }
check() {   # check KIND CONTAINER RUN_SQL USER DB PASSWORD SLEEP_SQL BEGIN_SQL
  local kind=$1 c=$2 run=$3 D=$T/$1; mkdir -p "$D"; export D
  echo "{\"kind\":\"$kind\",\"container\":\"$c\"}" > "$D/db.json"
  echo "create table stock (id int primary key, n int); insert into stock values (1, 9), (2, 9);" | $run
  local t0; t0=$(date +%s)
  bash "$ROOT/scripts/dbsample.sh" "$D/dbact.csv" 9 "$kind" "$c" "$4" "$5" "$6" & local s=$!
  sleep 3
  for o in "1 2" "2 1"; do set -- "$@"; read -r a b <<<"$o"
    echo "begin; update stock set n = n - 1 where id = $a; $7 update stock set n = n - 1 where id = $b; commit;" | $run >/dev/null 2>&1 & local p="${p:-} $!"; done
  # shellcheck disable=SC2086
  wait $p $s; db_deadlocks "$t0" > "$D/deadlocks.log"
  python3 - "$ROOT" "$D" "$kind" <<'PY' || fail=1
import csv, sys
sys.path.insert(0, sys.argv[1] + "/scripts"); import report
act = list(csv.DictReader(open(sys.argv[2] + "/dbact.csv"))); t = float(act[0]["ts"])
n = report.deadlocks_between(act, t + 0.5, t + 99); before = report.deadlocks_between(act, t - 1, t + 0.5)
tables = report.deadlock_tables(open(sys.argv[2] + "/deadlocks.log").read(), sys.argv[3])
ok = n == 1 and before == 0 and "stock" in tables
print("PASS" if ok else "FAIL", f"{sys.argv[3]}: a planted deadlock is counted ({n}) and its table named ({', '.join(tables) or 'none'})"); sys.exit(not ok)
PY
}
up pg; up my
check pg bench-dl-pg pg postgres postgres "" "select pg_sleep(1);"
check mysql bench-dl-my my root shop x "do sleep(1);"
exit $fail
