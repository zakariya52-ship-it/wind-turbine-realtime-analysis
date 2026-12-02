import json
import time
import random
import os
import math
import threading
import socket
import numpy as np
from datetime import datetime, timezone
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

# ======================
# MQTT CONFIGURATION
# ======================
BROKER = os.getenv("MQTT_BROKER_HOST", "mosquitto")
PORT = int(os.getenv("MQTT_BROKER_PORT", "1883"))
TOPIC = os.getenv("T102_MQTT_TOPIC", "wind/turbine/data/T102")
MQTT_USERNAME = os.getenv("MQTT_USERNAME", "").strip()
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
if bool(MQTT_USERNAME) != bool(MQTT_PASSWORD):
    raise RuntimeError("MQTT_USERNAME and MQTT_PASSWORD must both be set")
MQTT_KEEPALIVE_SECONDS = int(os.getenv("MQTT_KEEPALIVE_SECONDS", "60"))
MQTT_RECONNECT_MIN_SECONDS = int(os.getenv("MQTT_RECONNECT_MIN_SECONDS", "1"))
MQTT_RECONNECT_MAX_SECONDS = int(os.getenv("MQTT_RECONNECT_MAX_SECONDS", "30"))
MQTT_CONNECT_RETRY_SECONDS = float(os.getenv("MQTT_CONNECT_RETRY_SECONDS", "5"))
MQTT_PUBLISH_RETRY_SECONDS = float(os.getenv("MQTT_PUBLISH_RETRY_SECONDS", "1"))
MQTT_QOS = int(os.getenv("MQTT_QOS", "1"))
GENERATOR_RANDOM_SEED = int(os.getenv("GENERATOR_RANDOM_SEED", "42"))
ENERGY_MODE = os.getenv("ENERGY_MODE", "interval").strip().lower()
if ENERGY_MODE == "incremental":
    ENERGY_MODE = "interval"
if ENERGY_MODE not in {"interval", "cumulative"}:
    raise RuntimeError("ENERGY_MODE must be interval or cumulative")
PUBLISH_INTERVAL_SECONDS = float(os.getenv("GENERATOR_PUBLISH_INTERVAL_SECONDS", "1"))
if not math.isfinite(PUBLISH_INTERVAL_SECONDS) or PUBLISH_INTERVAL_SECONDS <= 0:
    raise RuntimeError(
        "GENERATOR_PUBLISH_INTERVAL_SECONDS must be a finite number greater than zero"
    )

connected = threading.Event()
client = mqtt.Client(
    CallbackAPIVersion.VERSION2,
    client_id=f"wind-generator-T102-{socket.gethostname()}",
    clean_session=False,
)
if MQTT_USERNAME:
    client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)

def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        connected.set()
    else:
        connected.clear()
        print(f"MQTT connection failed: {reason_code}", flush=True)

def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    connected.clear()
    if reason_code != 0:
        print(f"MQTT disconnected: {reason_code}; reconnecting", flush=True)

client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.reconnect_delay_set(
    min_delay=MQTT_RECONNECT_MIN_SECONDS,
    max_delay=MQTT_RECONNECT_MAX_SECONDS,
)

while True:
    try:
        client.connect(BROKER, PORT, MQTT_KEEPALIVE_SECONDS)
        break
    except OSError as exc:
        print(f"MQTT unavailable: {exc}; retrying", flush=True)
        time.sleep(MQTT_CONNECT_RETRY_SECONDS)

client.loop_start()

# ======================
# STATISTIQUES
# ======================
WIND_MEAN = float(os.getenv("T102_WIND_MEAN", "6.379473"))
WIND_STD = float(os.getenv("T102_WIND_STD", "2.7071"))
WIND_MIN = float(os.getenv("T102_WIND_MIN", "0.091922"))
WIND_MAX = float(os.getenv("T102_WIND_MAX", "21.32"))

POWER_MIN = float(os.getenv("T102_POWER_MIN", "-17.709999"))
POWER_MAX = float(os.getenv("T102_POWER_MAX", "2067.636475"))

NULL_PROBABILITY = float(os.getenv("T102_NULL_PROBABILITY", "0.05"))
WIND_POWER_FACTOR_MEAN = float(os.getenv("GENERATOR_WIND_POWER_FACTOR_MEAN", "90"))
WIND_POWER_FACTOR_STD = float(os.getenv("GENERATOR_WIND_POWER_FACTOR_STD", "25"))
NEGATIVE_POWER_PROBABILITY = float(
    os.getenv("GENERATOR_NEGATIVE_POWER_PROBABILITY", "0.1")
)
cumulative_energy_kwh = 0.0
last_sample_monotonic = None

if not 0 <= NULL_PROBABILITY <= 1:
    raise RuntimeError("T102_NULL_PROBABILITY must be between 0 and 1")
if not 0 <= NEGATIVE_POWER_PROBABILITY <= 1:
    raise RuntimeError("GENERATOR_NEGATIVE_POWER_PROBABILITY must be between 0 and 1")
if WIND_STD < 0 or WIND_MIN > WIND_MAX or POWER_MIN > POWER_MAX:
    raise RuntimeError("T102 wind and power distribution ranges are invalid")
np.random.seed(GENERATOR_RANDOM_SEED)

# ======================
# GENERATION D'UN MESSAGE
# ======================
def maybe_null(value):
    return None if random.random() < NULL_PROBABILITY else value

def generate_message(row_id):
    global cumulative_energy_kwh, last_sample_monotonic

    sample_time = datetime.now(timezone.utc)
    sample_monotonic = time.monotonic()
    interval_seconds = (
        None
        if last_sample_monotonic is None
        else max(0.0, sample_monotonic - last_sample_monotonic)
    )
    last_sample_monotonic = sample_monotonic

    # Wind speed
    wind_speed = np.random.normal(WIND_MEAN, WIND_STD)
    wind_speed = float(np.clip(wind_speed, WIND_MIN, WIND_MAX))
    wind_speed = maybe_null(round(wind_speed, 3))

    # Power
    if wind_speed is None:
        power = None
    else:
        power = wind_speed * np.random.normal(
            WIND_POWER_FACTOR_MEAN,
            WIND_POWER_FACTOR_STD,
        )

        if random.random() < NEGATIVE_POWER_PROBABILITY:
            power = -abs(power)

        power = float(np.clip(power, POWER_MIN, POWER_MAX))
        power = maybe_null(round(power, 2))

    # Energy export for the elapsed interval, or a cumulative counter.
    if power is None or interval_seconds is None:
        interval_energy = None
    elif power <= 0:
        interval_energy = 0.0
    else:
        interval_energy = power * (interval_seconds / 3600)
    if interval_energy is not None:
        cumulative_energy_kwh += interval_energy
    energy = (
        interval_energy
        if ENERGY_MODE == "interval"
        else cumulative_energy_kwh
    )

    payload = {
        "turbine_id": "T102",
        "# row": row_id,
        "data": {
            "# Date and time": sample_time.isoformat(
                timespec="milliseconds"
            ).replace("+00:00", "Z"),
            "Wind speed (m/s)": wind_speed,
            "Energy Export (kWh)": (
                round(energy, 6) if energy is not None else None
            ),
            "Power (kW)": power
        }
    }

    return payload

# ======================
# PUBLISH LOOP
# ======================
row = 0
while True:
    connected.wait()
    message = generate_message(row)
    pretty_json = json.dumps(message,indent=4)
    while True:
        connected.wait()
        info = client.publish(TOPIC, pretty_json, qos=MQTT_QOS)
        if info.rc == mqtt.MQTT_ERR_SUCCESS:
            break
        print(f"MQTT publish unavailable: {info.rc}; retrying", flush=True)
        time.sleep(MQTT_PUBLISH_RETRY_SECONDS)
    info.wait_for_publish()

    print(pretty_json)

    row += 1
    # Augmenter ou diminuer la vitesse de production des données
    time.sleep(PUBLISH_INTERVAL_SECONDS)
