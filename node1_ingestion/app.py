import json
import math
import os
import time
from datetime import datetime, timezone
from typing import Optional

import paho.mqtt.client as mqtt
import redis
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import BaseModel, ConfigDict, Field, field_validator


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


MQTT_HOST = required("MQTT_BROKER_HOST")
MQTT_PORT = int(required("MQTT_BROKER_PORT"))
TOPICS = [
    required("T101_MQTT_TOPIC"),
    required("T102_MQTT_TOPIC"),
    required("T103_MQTT_TOPIC"),
]
REDIS_HOST = required("REDIS_HOST")
REDIS_PORT = int(required("REDIS_PORT"))
REDIS_STREAM = required("REDIS_STREAM")


class CanonicalTelemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turbine_id: str = Field(min_length=1)
    timestamp: datetime
    wind_speed_ms: Optional[float] = None
    power_kw: Optional[float] = None
    energy_produced_kwh: Optional[float] = None
    grid_frequency_hz: Optional[float] = None
    source_row: Optional[int] = None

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
            parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")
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
    return CanonicalTelemetry(
        turbine_id=raw["turbine_id"],
        timestamp=timestamp,
        wind_speed_ms=data.get("Wind speed (m/s)"),
        power_kw=data.get("Power (kW)"),
        energy_produced_kwh=data.get("Energy Export (kWh)"),
        grid_frequency_hz=data.get("Grid Frequency (Hz)"),
        source_row=raw.get("# row"),
    )


def redis_client():
    while True:
        try:
            client = redis.Redis(
                host=REDIS_HOST,
                port=REDIS_PORT,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=5,
            )
            client.ping()
            return client
        except redis.RedisError as exc:
            print(f"Redis unavailable: {exc}; retrying", flush=True)
            time.sleep(5)


stream = redis_client()


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code != 0:
        print(f"MQTT connection failed: {reason_code}", flush=True)
        return
    for topic in TOPICS:
        client.subscribe(topic)


def on_message(client, userdata, message):
    global stream
    try:
        raw = sanitize(json.loads(message.payload.decode("utf-8")))
        canonical = normalize_payload(raw)
        payload = canonical.model_dump_json()
        stream.xadd(REDIS_STREAM, {"payload": payload})
        print(
            f"Published {canonical.turbine_id} {canonical.timestamp.isoformat()}",
            flush=True,
        )
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        print(f"Rejected MQTT message on {message.topic}: {exc}", flush=True)
    except redis.RedisError as exc:
        print(f"Redis publish unavailable: {exc}; reconnecting", flush=True)
        stream = redis_client()


def main():
    mqtt_client = mqtt.Client(CallbackAPIVersion.VERSION2)
    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_message

    while True:
        try:
            mqtt_client.connect(MQTT_HOST, MQTT_PORT, 60)
            mqtt_client.loop_forever(retry_first_connection=True)
        except Exception as exc:
            print(f"MQTT unavailable: {exc}; retrying", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
