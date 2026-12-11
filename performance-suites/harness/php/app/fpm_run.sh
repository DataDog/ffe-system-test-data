#!/bin/sh
# Starts PHP-FPM in the container and sends FastCGI requests to fpm_ttr.php.
# Prints one JSON line per request with the client wall time since FPM start.
set -eu

req() {
  # $1 label, $2 query string
  t_req=$(date +%s%N)
  body=$(SCRIPT_FILENAME=/bench/app/fpm_ttr.php SCRIPT_NAME=/fpm_ttr.php REQUEST_METHOD=GET \
    QUERY_STRING="$2" cgi-fcgi -bind -connect 127.0.0.1:9000 | sed '1,/^\r\{0,1\}$/d')
  t_done=$(date +%s%N)
  printf '{"label":"%s","since_fpm_start_ns":%s,"client_wall_ns":%s,"server":%s}\n' \
    "$1" "$((t_done - t_start))" "$((t_done - t_req))" "$body"
}

t_start=$(date +%s%N)
php-fpm -F >/tmp/fpm.log 2>&1 &
fpm_pid=$!
i=0
# A plain TCP connect, without ddtrace (-n), so no request starts the sidecar before the timed one.
until php -n -r 'exit(@fsockopen("127.0.0.1", 9000) ? 0 : 1);'; do
  i=$((i + 1)); [ "$i" -gt 2000 ] && { echo "fpm did not start" >&2; cat /tmp/fpm.log >&2; exit 1; }
  sleep 0.005
done

req first ""
# Two more requests at once, so both workers serve one.
req second_a "" > /tmp/a & pa=$!
req second_b "" > /tmp/b & pb=$!
wait "$pa" "$pb"
cat /tmp/a /tmp/b
sleep "${BENCH_LATER_DELAY_S:-5}"
req later "checks=1"
kill -QUIT "$fpm_pid" 2>/dev/null || true
