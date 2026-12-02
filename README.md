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

Open the operations dashboard at `http://localhost:8501` and the provisioned
pipeline-health dashboard at `http://localhost:3000` (default credentials:
`admin` / `change-me` when initialized from `.env.example`; change them in
`.env` before exposing Grafana beyond localhost).
Prometheus is available at `http://localhost:9090`.

Grafana loads its Prometheus datasource and **Wind Turbine Pipeline Health**
dashboard automatically. Prometheus scrapes ingestion/storage metrics and
probes Streamlit, Mosquitto, Redis, and MongoDB endpoints.

## Environment

`.env.example` is the grouped inventory of supported deployment and tuning
settings. Copy it to `.env` once, then edit `.env`; Compose loads it on each
invocation. Keep real SMTP and optional MQTT credentials only in `.env`, never
in the example file.

The settings cover image tags and ports, MQTT topics/authentication, generator
distributions and cadence, Redis Streams retention/consumer/batch behavior,
MongoDB connection and collection, enrichment constants, analytics limits and
refresh behavior, health checks, Prometheus/Blackbox timing, Grafana SMTP, and
alert thresholds/routing. Redis and MongoDB currently run without authentication;
there are no password variables for them.

`BATCH_SIZE=100` and `BATCH_FLUSH_SECONDS=1` preserve storage micro-batching.
`REDIS_MAX_STREAM_LEN` configures bounded stream retention, while
`ALERT_REDIS_STREAM_LENGTH` independently sets the backlog alert threshold.
Optional `MQTT_USERNAME` and `MQTT_PASSWORD` enable Mosquitto authentication;
when supplied together, anonymous access is disabled.

For Gmail alert delivery, set `GF_SMTP_USER` and `GF_SMTP_PASSWORD` in `.env`
using the sender address and a Google App Password. `ALERT_EMAIL` is the
notification recipient. Grafana's sample admin password is for local
development only.

After editing `.env`, apply settings to the existing Compose services with:

```powershell
docker compose up -d --no-deps --force-recreate mosquitto redis mongo scripts_wind_turbine node1_ingestion node2_storage node3_analytics blackbox_exporter cadvisor prometheus grafana
```

For a narrower restart, replace the service list with only the services that
consume the changed variables. Changes to Python source also require rebuilding
the corresponding application image.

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
