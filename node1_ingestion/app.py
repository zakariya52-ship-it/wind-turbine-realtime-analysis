import hashlib
import json
import math
import os
import socket
import time
from datetime import datetime, timezone
from typing import Optional

import paho.mqtt.client as mqtt
import redis
from paho.mqtt.enums import CallbackAPIVersion
from prometheus_client import Counter, start_http_server
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


MQTT_HOST = required("MQTT_BROKER_HOST")
MQTT_PORT = int(required("MQTT_BROKER_PORT"))
MQTT_USERNAME = os.getenv("MQTT_USERNAME", "").strip()
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
if bool(MQTT_USERNAME) != bool(MQTT_PASSWORD):
    raise RuntimeError("MQTT_USERNAME and MQTT_PASSWORD must both be set")
MQTT_KEEPALIVE_SECONDS = int(os.getenv("MQTT_KEEPALIVE_SECONDS", "60"))
MQTT_CONNECT_RETRY_SECONDS = float(os.getenv("MQTT_CONNECT_RETRY_SECONDS", "5"))
MQTT_RECONNECT_MIN_SECONDS = int(os.getenv("MQTT_RECONNECT_MIN_SECONDS", "1"))
MQTT_RECONNECT_MAX_SECONDS = int(os.getenv("MQTT_RECONNECT_MAX_SECONDS", "30"))
MQTT_QOS = int(os.getenv("MQTT_QOS", "1"))
TOPICS = [
    required("T101_MQTT_TOPIC"),
    required("T102_MQTT_TOPIC"),
    required("T103_MQTT_TOPIC"),
]
TOPIC_TO_TURBINE = dict(zip(TOPICS, ("T101", "T102", "T103")))
if len(TOPIC_TO_TURBINE) != len(TOPICS):
    raise RuntimeError(
        "T101_MQTT_TOPIC, T102_MQTT_TOPIC, and T103_MQTT_TOPIC must be unique"
    )
REDIS_HOST = required("REDIS_HOST")
REDIS_PORT = int(required("REDIS_PORT"))
REDIS_STREAM = required("REDIS_STREAM")
REDIS_STREAM_MAXLEN = int(os.getenv("REDIS_STREAM_MAXLEN", "50000"))
REDIS_CONNECT_TIMEOUT_SECONDS = float(
    os.getenv("REDIS_CONNECT_TIMEOUT_SECONDS", "5")
)
REDIS_SOCKET_TIMEOUT_SECONDS = float(
    os.getenv("REDIS_SOCKET_TIMEOUT_SECONDS", "5")
)
REDIS_RECONNECT_SECONDS = float(os.getenv("REDIS_RECONNECT_SECONDS", "5"))
if REDIS_STREAM_MAXLEN < 1:
    raise RuntimeError("REDIS_STREAM_MAXLEN must be greater than zero")
METRICS_PORT = int(os.getenv("INGESTION_METRICS_PORT", "8000"))
RATED_CAPACITY_KW = float(os.getenv("RATED_CAPACITY_KW", "2000"))
POWER_CURVE_CUT_IN_MS = float(os.getenv("POWER_CURVE_CUT_IN_MS", "3"))
POWER_CURVE_RATED_MS = float(os.getenv("POWER_CURVE_RATED_MS", "12"))
POWER_CURVE_CUT_OUT_MS = float(os.getenv("POWER_CURVE_CUT_OUT_MS", "25"))

INGESTION_MESSAGES = Counter(
    "wind_ingestion_messages",
    "MQTT messages accepted into Redis or rejected during validation",
    ["status"],
)
INGESTION_REDIS_RETRIES = Counter(
    "wind_ingestion_redis_retries",
    "Redis publish retries in the ingestion service",
)

PUBLISH_ENRICHED_MESSAGE = """
local payload = cjson.decode(ARGV[3])
local previous_event_id = redis.call('GET', KEYS[3])
if previous_event_id == payload['event_id'] then
    return 'duplicate'
end

local event_time = tonumber(ARGV[2])
local previous_time = tonumber(redis.call('GET', KEYS[2]))
local elapsed_hours = 0
if previous_time and event_time > previous_time then
    elapsed_hours = (event_time - previous_time) / 3600000000
end
payload['dt_hours'] = elapsed_hours

local message_id = redis.call(
    'XADD', KEYS[1], 'ACKED', 'MAXLEN', '~', ARGV[1], '*',
    'payload', cjson.encode(payload)
)
if not previous_time or event_time >= previous_time then
    redis.call('SET', KEYS[2], event_time)
    redis.call('SET', KEYS[3], payload['event_id'])
end
return message_id
"""


def make_event_id(turbine_id: str, timestamp: datetime, source_row: int) -> str:
    timestamp_key = timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
    key = f"{turbine_id}\0{timestamp_key}\0{source_row}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class CanonicalTelemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turbine_id: str = Field(min_length=1)
    timestamp: datetime
    wind_speed_ms: Optional[float] = None
    power_kw: Optional[float] = None
    raw_power_kw: Optional[float] = None
    energy_produced_kwh: Optional[float] = None
    grid_frequency_hz: Optional[float] = None
    power_state: str = "unavailable"
    active_power_kw: Optional[float] = None
    expected_power_kw: float = 0.0
    dt_hours: float = 0.0
    production_efficiency: float = 0.0
    capture_ratio: float = 0.0
    capacity_factor_instant: float = 0.0
    anomaly_type: Optional[str] = None
    severity: str = "None"
    risk_score: float = 0.0
    source_row: int = Field(ge=0, strict=True)
    event_id: Optional[str] = None

    @field_validator("turbine_id")
    @classmethod
    def allowed_turbine(cls, value: str) -> str:
        if value not in {"T101", "T102", "T103"}:
            raise ValueError("turbine_id must be T101, T102, or T103")
        return value

    @field_validator(
        "timestamp", mode="before"
    )
    @classmethod
    def normalize_timestamp(cls, value):
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            raise ValueError("timestamp must be an ISO-8601 string or datetime")
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @field_validator("wind_speed_ms", "power_kw", "energy_produced_kwh", "grid_frequency_hz")
    @classmethod
    def finite_optional_float(cls, value):
        if value is None:
            return None
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("numeric values must be finite")
        return number

    @model_validator(mode="after")
    def derive_event_id(self):
        expected = make_event_id(self.turbine_id, self.timestamp, self.source_row)
        if self.event_id is not None and self.event_id != expected:
            raise ValueError("event_id does not match the telemetry key")
        self.event_id = expected

        raw_power = self.raw_power_kw
        if raw_power is None:
            self.power_state = "unavailable"
            self.active_power_kw = None
        elif raw_power < 0:
            self.power_state = "standby_draw"
            self.active_power_kw = 0.0
        elif raw_power > 0:
            self.power_state = "generating"
            self.active_power_kw = float(raw_power)
        else:
            self.power_state = "idle"
            self.active_power_kw = 0.0

        wind_speed = self.wind_speed_ms
        expected_power = 0.0
        if wind_speed is not None:
            if POWER_CURVE_CUT_IN_MS < wind_speed < POWER_CURVE_RATED_MS:
                expected_power = RATED_CAPACITY_KW * (
                    (wind_speed**3 - POWER_CURVE_CUT_IN_MS**3)
                    / (POWER_CURVE_RATED_MS**3 - POWER_CURVE_CUT_IN_MS**3)
                )
            elif POWER_CURVE_RATED_MS <= wind_speed < POWER_CURVE_CUT_OUT_MS:
                expected_power = RATED_CAPACITY_KW
        self.expected_power_kw = round(expected_power, 2)

        active_power = self.active_power_kw
        if (
            active_power is not None
            and active_power > 0
            and wind_speed is not None
            and wind_speed > 0
        ):
            self.production_efficiency = round(active_power / wind_speed, 2)
        else:
            self.production_efficiency = 0.0

        if self.expected_power_kw > 0:
            self.capture_ratio = min(
                100.0,
                max(
                    0.0,
                    (active_power / self.expected_power_kw) * 100
                    if active_power is not None
                    else 0.0,
                ),
            )
        else:
            self.capture_ratio = (
                100.0 if active_power == 0 else 0.0
            )
        self.capacity_factor_instant = (
            (active_power / RATED_CAPACITY_KW) * 100
            if active_power is not None
            else 0.0
        )

        if self.power_state == "unavailable":
            self.anomaly_type, self.severity = "Power unavailable", "High"
        elif self.power_state == "standby_draw":
            self.anomaly_type, self.severity = "Standby / negative draw", "Medium"
        elif self.expected_power_kw > 100 and self.capture_ratio < 60:
            self.anomaly_type, self.severity = "Power / wind mismatch", "Medium"
        else:
            self.anomaly_type, self.severity = None, "None"

        self.risk_score = min(
            100.0,
            max(0.0, 100.0 - self.capture_ratio),
        )
        if self.power_state == "unavailable":
            self.risk_score = 100.0
        elif self.power_state == "standby_draw":
            self.risk_score = max(50.0, self.risk_score)
        return self


def sanitize(value):
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, str) and value.strip().lower() == "nan":
        return None
    if isinstance(value, dict):
        return {key: sanitize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    return value


def normalize_payload(raw: dict) -> CanonicalTelemetry:
    data = raw["data"]
    timestamp = data["# Date and time"]
    raw_power = data.get("Power (kW)")
    return CanonicalTelemetry(
        turbine_id=raw["turbine_id"],
        timestamp=timestamp,
        wind_speed_ms=data.get("Wind speed (m/s)"),
        power_kw=raw_power,
        raw_power_kw=raw_power,
        energy_produced_kwh=data.get("Energy Export (kWh)"),
        grid_frequency_hz=data.get("Grid Frequency (Hz)"),
        source_row=raw["# row"],
    )


def redis_client():
    while True:
        try:
            client = redis.Redis(
                host=REDIS_HOST,
                port=REDIS_PORT,
                decode_responses=True,
                socket_connect_timeout=REDIS_CONNECT_TIMEOUT_SECONDS,
                socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
            )
            client.ping()
            return client
        except redis.RedisError as exc:
            print(f"Redis unavailable: {exc}; retrying", flush=True)
            time.sleep(REDIS_RECONNECT_SECONDS)


stream = redis_client()


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code != 0:
        print(f"MQTT connection failed: {reason_code}", flush=True)
        return
    for topic in TOPICS:
        client.subscribe(topic, qos=MQTT_QOS)


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    if reason_code != 0:
        print(f"MQTT disconnected: {reason_code}; reconnecting", flush=True)


def on_message(client, userdata, message):
    global stream
    expected_turbine = TOPIC_TO_TURBINE.get(message.topic)
    if expected_turbine is None:
        INGESTION_MESSAGES.labels(status="rejected").inc()
        print(f"Rejected message from unsubscribed topic {message.topic}", flush=True)
        return
    try:
        raw = sanitize(json.loads(message.payload.decode("utf-8")))
        canonical = normalize_payload(raw)
        if canonical.turbine_id != expected_turbine:
            raise ValueError(
                f"turbine_id {canonical.turbine_id} does not match topic "
                f"{message.topic} ({expected_turbine})"
            )
        payload = canonical.model_dump_json()
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        INGESTION_MESSAGES.labels(status="rejected").inc()
        print(f"Rejected MQTT message on {message.topic}: {exc}", flush=True)
        return

    while True:
        try:
            event_time_us = int(canonical.timestamp.timestamp() * 1_000_000)
            result = stream.eval(
                PUBLISH_ENRICHED_MESSAGE,
                3,
                REDIS_STREAM,
                f"{REDIS_STREAM}:last-timestamp:{canonical.turbine_id}",
                f"{REDIS_STREAM}:last-event:{canonical.turbine_id}",
                REDIS_STREAM_MAXLEN,
                event_time_us,
                payload,
            )
            INGESTION_MESSAGES.labels(status="accepted").inc()
            if result == "duplicate":
                print(f"Skipped duplicate event {canonical.event_id}", flush=True)
            else:
                print(
                    f"Published {canonical.turbine_id} "
                    f"{canonical.timestamp.isoformat()}",
                    flush=True,
                )
            return
        except redis.RedisError as exc:
            INGESTION_REDIS_RETRIES.inc()
            print(f"Redis publish unavailable: {exc}; reconnecting", flush=True)
            time.sleep(REDIS_RECONNECT_SECONDS)
            stream = redis_client()


def main():
    start_http_server(METRICS_PORT)
    print(f"Ingestion metrics listening on :{METRICS_PORT}", flush=True)
    mqtt_client = mqtt.Client(
        CallbackAPIVersion.VERSION2,
        client_id=f"wind-node1-ingestion-{socket.gethostname()}",
        clean_session=False,
    )
    if MQTT_USERNAME:
        mqtt_client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)
    mqtt_client.on_connect = on_connect
    mqtt_client.on_disconnect = on_disconnect
    mqtt_client.on_message = on_message
    mqtt_client.reconnect_delay_set(
        min_delay=MQTT_RECONNECT_MIN_SECONDS,
        max_delay=MQTT_RECONNECT_MAX_SECONDS,
    )

    while True:
        try:
            mqtt_client.connect(
                MQTT_HOST,
                MQTT_PORT,
                MQTT_KEEPALIVE_SECONDS,
            )
            mqtt_client.loop_forever(retry_first_connection=True)
        except Exception as exc:
            print(f"MQTT unavailable: {exc}; retrying", flush=True)
            time.sleep(MQTT_CONNECT_RETRY_SECONDS)


if __name__ == "__main__":
    main()
