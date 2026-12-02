#!/bin/sh
set -eu

sed \
  -e "s|@BLACKBOX_HTTP_TIMEOUT@|${BLACKBOX_HTTP_TIMEOUT:-3s}|g" \
  -e "s|@BLACKBOX_TCP_TIMEOUT@|${BLACKBOX_TCP_TIMEOUT:-3s}|g" \
  /etc/blackbox_exporter/config.yml.template > /tmp/blackbox.yml

exec /bin/blackbox_exporter \
  --config.file=/tmp/blackbox.yml \
  --web.listen-address=":${BLACKBOX_EXPORTER_INTERNAL_PORT:-9115}"
