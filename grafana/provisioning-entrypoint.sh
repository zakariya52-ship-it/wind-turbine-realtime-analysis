#!/bin/sh
set -eu

provisioning_dir=/tmp/grafana-provisioning
dashboard_files_dir="$provisioning_dir/dashboard-files"
mkdir -p "$provisioning_dir"
cp -R /etc/grafana/provisioning/. "$provisioning_dir/"
mkdir -p "$provisioning_dir/plugins" "$dashboard_files_dir"

if [ "${GF_SMTP_ENABLED:-true}" = "true" ] &&
  { [ -z "${GF_SMTP_USER:-}" ] || [ -z "${GF_SMTP_PASSWORD:-}" ] || [ -z "${GF_SMTP_FROM_ADDRESS:-}" ]; }; then
  echo "WARNING: SMTP is enabled but credentials or sender address are missing; email alerts cannot be delivered." >&2
fi

for dashboard in /var/lib/grafana/dashboards/*.json; do
  [ -f "$dashboard" ] || continue
  dashboard_name=${dashboard##*/}
  sed \
    "s|@COMPOSE_PROJECT_NAME@|${COMPOSE_PROJECT_NAME:-nosql-observability-validation}|g" \
    "$dashboard" \
    > "$dashboard_files_dir/$dashboard_name"
done

for dashboard_provider in "$provisioning_dir"/dashboards/*.yml; do
  [ -f "$dashboard_provider" ] || continue
  sed \
    "s|/var/lib/grafana/dashboards|$dashboard_files_dir|g" \
    "$dashboard_provider" \
    > "$dashboard_provider.tmp"
  mv "$dashboard_provider.tmp" "$dashboard_provider"
done

sed \
  -e "s|@ALERT_EMAIL@|${ALERT_EMAIL:-field6907@gmail.com}|g" \
  -e "s|@COMPOSE_PROJECT_NAME@|${COMPOSE_PROJECT_NAME:-nosql-observability-validation}|g" \
  -e "s|@ALERT_RULE_EVALUATION_INTERVAL@|${ALERT_RULE_EVALUATION_INTERVAL:-30s}|g" \
  -e "s|@ALERT_TARGET_DOWN_FOR@|${ALERT_TARGET_DOWN_FOR:-1m}|g" \
  -e "s|@ALERT_PROBE_FAILURE_FOR@|${ALERT_PROBE_FAILURE_FOR:-1m}|g" \
  -e "s|@ALERT_CORE_CONTAINER_DOWN_FOR@|${ALERT_CORE_CONTAINER_DOWN_FOR:-1m}|g" \
  -e "s|@ALERT_MEMORY_USAGE_RATIO@|${ALERT_MEMORY_USAGE_RATIO:-0.85}|g" \
  -e "s|@ALERT_MEMORY_FOR@|${ALERT_MEMORY_FOR:-2m}|g" \
  -e "s|@ALERT_CPU_USAGE_RATIO@|${ALERT_CPU_USAGE_RATIO:-0.85}|g" \
  -e "s|@ALERT_CPU_RATE_WINDOW@|${ALERT_CPU_RATE_WINDOW:-2m}|g" \
  -e "s|@ALERT_CPU_FOR@|${ALERT_CPU_FOR:-2m}|g" \
  -e "s|@ALERT_REDIS_STREAM_LENGTH@|${ALERT_REDIS_STREAM_LENGTH:-1000}|g" \
  -e "s|@ALERT_REDIS_STREAM_FOR@|${ALERT_REDIS_STREAM_FOR:-2m}|g" \
  /etc/grafana/provisioning/alerting/rules.yml \
  > "$provisioning_dir/alerting/rules.yml"

sed \
  -e "s|@ALERT_EMAIL@|${ALERT_EMAIL:-field6907@gmail.com}|g" \
  /etc/grafana/provisioning/alerting/contact-points.yml \
  > "$provisioning_dir/alerting/contact-points.yml"

sed \
  -e "s|@ALERT_GROUP_WAIT@|${ALERT_GROUP_WAIT:-30s}|g" \
  -e "s|@ALERT_GROUP_INTERVAL@|${ALERT_GROUP_INTERVAL:-5m}|g" \
  -e "s|@ALERT_REPEAT_INTERVAL@|${ALERT_REPEAT_INTERVAL:-4h}|g" \
  /etc/grafana/provisioning/alerting/policies.yml \
  > "$provisioning_dir/alerting/policies.yml"

sed \
  -e "s|@PROMETHEUS_INTERNAL_PORT@|${PROMETHEUS_INTERNAL_PORT:-9090}|g" \
  /etc/grafana/provisioning/datasources/prometheus.yml \
  > "$provisioning_dir/datasources/prometheus.yml"

export GF_PATHS_PROVISIONING="$provisioning_dir"
exec /run.sh "$@"
