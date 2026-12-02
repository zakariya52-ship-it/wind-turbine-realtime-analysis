#!/bin/sh
set -eu

if [ -n "${MQTT_USERNAME:-}" ] || [ -n "${MQTT_PASSWORD:-}" ]; then
  if [ -z "${MQTT_USERNAME:-}" ] || [ -z "${MQTT_PASSWORD:-}" ]; then
    echo "MQTT_USERNAME and MQTT_PASSWORD must both be set" >&2
    exit 1
  fi
  mosquitto_passwd -b -c /tmp/mosquitto.passwd "$MQTT_USERNAME" "$MQTT_PASSWORD"
  MOSQUITTO_EFFECTIVE_ALLOW_ANONYMOUS=false
else
  MOSQUITTO_EFFECTIVE_ALLOW_ANONYMOUS="${MOSQUITTO_ALLOW_ANONYMOUS:-true}"
  if [ "$MOSQUITTO_EFFECTIVE_ALLOW_ANONYMOUS" != "true" ]; then
    echo "Set both MQTT_USERNAME and MQTT_PASSWORD when anonymous access is disabled" >&2
    exit 1
  fi
fi

sed \
  -e "s|@MOSQUITTO_LISTENER_PORT@|${MOSQUITTO_LISTENER_PORT:-1883}|g" \
  -e "s|@MOSQUITTO_ALLOW_ANONYMOUS@|$MOSQUITTO_EFFECTIVE_ALLOW_ANONYMOUS|g" \
  -e "s|@MOSQUITTO_PERSISTENCE@|${MOSQUITTO_PERSISTENCE:-true}|g" \
  -e "s|@MOSQUITTO_PERSISTENCE_LOCATION@|${MOSQUITTO_PERSISTENCE_LOCATION:-/mosquitto/data/}|g" \
  /mosquitto/config/mosquitto.conf.template > /tmp/mosquitto.conf

if [ -n "${MQTT_USERNAME:-}" ]; then
  printf '\npassword_file /tmp/mosquitto.passwd\n' >> /tmp/mosquitto.conf
fi

exec /usr/sbin/mosquitto -c /tmp/mosquitto.conf
