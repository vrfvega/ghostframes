#!/bin/sh
# Run the pruner on CRON_SCHEDULE. busybox crond gives no environment to its
# jobs, so the current one is dumped to a file the job sources first.
set -e
mkdir -p /etc/crontabs /var/log
export -p | sed 's/^export /export /' > /etc/janitor.env

cat > /usr/local/bin/run-janitor <<'RUN'
#!/bin/sh
. /etc/janitor.env
exec /usr/local/bin/python3 /app/prune_dangling.py
RUN
chmod +x /usr/local/bin/run-janitor

echo "${CRON_SCHEDULE:-0 5 * * *} /usr/local/bin/run-janitor >> /proc/1/fd/1 2>&1" > /etc/crontabs/root
echo "janitor: schedule '${CRON_SCHEDULE:-0 5 * * *}' (dry_run=${DRY_RUN:-false})"

if [ "${RUN_ON_START:-false}" = "true" ]; then
  echo "janitor: RUN_ON_START set, running once now"
  run-janitor || echo "janitor: initial run exited $?"
fi

exec crond -f -l 8
