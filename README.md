# Wind Turbine NoSQL MVP

This workspace runs a real-time MQTT -> Redis Streams -> MongoDB -> Streamlit pipeline for T101, T102, and T103.

## Prerequisites

- Docker Engine with Docker Compose
- At least 4 GB of available memory

## Run

```powershell
Copy-Item .env.example .env
docker compose up --build -d
```

Open the dashboard at `http://localhost:8501`.

## Environment

Copy `.env.example` to `.env` and change values when needed. Docker Compose supplies all service configuration as environment variables.

Key settings:

- `ENERGY_MODE=incremental` because the generator scripts emit an energy export delta per record.
- `MONGO_DATABASE` and `MONGO_COLLECTION` select the MongoDB target.
- `REDIS_STREAM` and `REDIS_CONSUMER_GROUP` select the Redis Streams transport.
- `MQTT_BROKER_HOST` and `MQTT_BROKER_PORT` select Mosquitto.
- Turbine MQTT topics are configurable with `T101_MQTT_TOPIC`, `T102_MQTT_TOPIC`, and `T103_MQTT_TOPIC`.

## Operations

The Compose services use `restart: unless-stopped`. Infrastructure data is retained in the `redis_data` and `mongo_data` named volumes.

Stop the stack without deleting data:

```powershell
docker compose down
```

Reset the databases:

```powershell
docker compose down -v
```
