import hashlib
import json
import math
import os
import socket
import time
from datetime import datetime, timezone
from typing import Optional

import redis
from pymongo import MongoClient, UpdateOne
from pymongo.errors import BulkWriteError, DuplicateKeyError, PyMongoError
from prometheus_client import Counter, Gauge, Histogram, start_http_server
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


REDIS_HOST = required("REDIS_HOST")
REDIS_PORT = int(required("REDIS_PORT"))
REDIS_STREAM = required("REDIS_STREAM")
REDIS_CONSUMER_GROUP = required("REDIS_CONSUMER_GROUP")
REDIS_CONSUMER_NAME_BASE = required("REDIS_CONSUMER_NAME")
REDIS_CONSUMER_INSTANCE_ID = (
    os.getenv("REDIS_CONSUMER_INSTANCE_ID", "").strip() or socket.gethostname()
)
REDIS_CONSUMER_NAME = (
    f"{REDIS_CONSUMER_NAME_BASE}-{REDIS_CONSUMER_INSTANCE_ID}"
)
REDIS_BLOCK_MS = int(required("REDIS_BLOCK_MS"))
REDIS_PENDING_IDLE_MS = int(os.getenv("REDIS_PENDING_IDLE_MS", "60000"))
REDIS_STREAM_MAX_LEN = int(os.getenv("REDIS_STREAM_MAX_LEN", "200"))
REDIS_CONNECT_TIMEOUT_SECONDS = float(
    os.getenv("REDIS_CONNECT_TIMEOUT_SECONDS", "5")
)
REDIS_STORAGE_SOCKET_TIMEOUT_SECONDS = float(
    os.getenv("REDIS_STORAGE_SOCKET_TIMEOUT_SECONDS", "15")
)
REDIS_RECONNECT_SECONDS = float(os.getenv("REDIS_RECONNECT_SECONDS", "5"))
REDIS_CLAIM_COUNT = int(os.getenv("REDIS_CLAIM_COUNT", "100"))
REDIS_READ_COUNT = int(os.getenv("REDIS_READ_COUNT", "100"))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "100"))
BATCH_FLUSH_SECONDS = float(os.getenv("BATCH_FLUSH_SECONDS", "1"))
if REDIS_STREAM_MAX_LEN < 1:
    raise RuntimeError("REDIS_STREAM_MAX_LEN must be greater than zero")
if REDIS_BLOCK_MS < 1:
    raise RuntimeError("REDIS_BLOCK_MS must be greater than zero")
if REDIS_PENDING_IDLE_MS < 1:
    raise RuntimeError("REDIS_PENDING_IDLE_MS must be greater than zero")
if BATCH_SIZE < 1:
    raise RuntimeError("BATCH_SIZE must be greater than zero")
if (
    not math.isfinite(BATCH_FLUSH_SECONDS)
    or BATCH_FLUSH_SECONDS <= 0
):
    raise RuntimeError(
        "BATCH_FLUSH_SECONDS must be a finite number greater than zero"
    )
MONGO_HOST = required("MONGO_HOST")
MONGO_PORT = int(required("MONGO_PORT"))
MONGO_DATABASE = required("MONGO_DATABASE")
MONGO_COLLECTION = required("MONGO_COLLECTION")
MONGO_CONNECT_TIMEOUT_MS = int(os.getenv("MONGO_CONNECT_TIMEOUT_MS", "5000"))
MONGO_RECONNECT_SECONDS = float(os.getenv("MONGO_RECONNECT_SECONDS", "5"))
METRICS_PORT = int(os.getenv("STORAGE_METRICS_PORT", "8000"))
METRICS_REFRESH_SECONDS = float(os.getenv("METRICS_REFRESH_SECONDS", "5"))

STORAGE_BATCHES = Counter(
    "wind_storage_batches",
    "Redis Stream batches processed by the storage service",
)
MONGO_UPSERTS = Counter(
    "wind_mongo_upserts",
    "Telemetry upsert operations successfully persisted",
)
MONGO_FALLBACK_OPERATIONS = Counter(
    "wind_mongo_fallback_operations",
    "Per-message MongoDB fallback operations attempted after bulk-write errors",
)
MONGO_WRITE_FAILURES = Counter(
    "wind_mongo_write_failures",
    "MongoDB writes still failing after per-message fallback",
)
MONGO_BULK_WRITE_DURATION = Histogram(
    "wind_mongo_bulk_write_duration_seconds",
    "MongoDB bulk_write call duration in seconds",
)
REDIS_STREAM_LENGTH = Gauge(
    "wind_redis_stream_length",
    "Current Redis Stream length",
)
REDIS_PENDING_ENTRIES = Gauge(
    "wind_redis_pending_entries",
    "Current Redis consumer-group pending-entry count",
)
REDIS_CONSUMER_LAG = Gauge(
    "wind_redis_consumer_lag",
    "Redis consumer-group lag; -1 means Redis could not determine it",
)
REDIS_RECLAIMED_MESSAGES = Counter(
    "wind_redis_reclaimed_messages",
    "Pending Redis Stream messages reclaimed with XAUTOCLAIM",
)
METRICS_COLLECTION_ERRORS = Counter(
    "wind_metrics_collection_errors",
    "Failures while reading Redis metrics; these do not stop message processing",
)


def acknowledge_entries(redis_client, message_ids):
    if not message_ids:
        return
    redis_client.xack(REDIS_STREAM, REDIS_CONSUMER_GROUP, *message_ids)



def delete_confirmed_entries(redis_client, confirmed_message_ids):
    if len(confirmed_message_ids) < BATCH_SIZE:
        return

    confirmed_set = set(confirmed_message_ids)

    entries = redis_client.xrange(
        REDIS_STREAM,
        min="-",
        max="+",
    )

    batch_ids = []

    for message_id, _ in entries:
        if message_id in confirmed_set:
            batch_ids.append(message_id)

        if len(batch_ids) == BATCH_SIZE:
            break

    if len(batch_ids) < BATCH_SIZE:
        return

    redis_client.xdel(REDIS_STREAM, *batch_ids)

    deleted_set = set(batch_ids)

    confirmed_message_ids[:] = [
        msg_id for msg_id in confirmed_message_ids
        if msg_id not in deleted_set
    ]

def update_stream_metrics(redis_client):
    try:
        REDIS_STREAM_LENGTH.set(redis_client.xlen(REDIS_STREAM))
        pending = redis_client.xpending(
            REDIS_STREAM,
            REDIS_CONSUMER_GROUP,
        ).get("pending", 0)
        REDIS_PENDING_ENTRIES.set(pending)

        group = next(
            (
                info
                for info in redis_client.xinfo_groups(REDIS_STREAM)
                if info.get("name") == REDIS_CONSUMER_GROUP
            ),
            None,
        )
        lag = group.get("lag") if group is not None else None
        REDIS_CONSUMER_LAG.set(lag if isinstance(lag, int) else -1)
    except redis.RedisError as exc:
        METRICS_COLLECTION_ERRORS.inc()
        print(f"Unable to refresh Redis metrics: {exc}", flush=True)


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

    @field_validator("timestamp", mode="before")
    @classmethod
    def normalize_timestamp(cls, value):
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            raise ValueError("timestamp must be ISO-8601")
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
    def validate_event_id(self):
        expected = make_event_id(self.turbine_id, self.timestamp, self.source_row)
        if self.event_id is not None and self.event_id != expected:
            raise ValueError("event_id does not match the telemetry key")
        self.event_id = expected
        return self


def connect_redis():
    while True:
        try:
            client = redis.Redis(
                host=REDIS_HOST,
                port=REDIS_PORT,
                decode_responses=True,
                socket_connect_timeout=REDIS_CONNECT_TIMEOUT_SECONDS,
                socket_timeout=REDIS_STORAGE_SOCKET_TIMEOUT_SECONDS,
            )
            client.ping()
            return client
        except redis.RedisError as exc:
            print(f"Redis unavailable: {exc}; retrying", flush=True)
            time.sleep(REDIS_RECONNECT_SECONDS)


def connect_mongo():
    while True:
        try:
            client = MongoClient(
                host=MONGO_HOST,
                port=MONGO_PORT,
                serverSelectionTimeoutMS=MONGO_CONNECT_TIMEOUT_MS,
            )
            client.admin.command("ping")
            return client
        except PyMongoError as exc:
            print(f"MongoDB unavailable: {exc}; retrying", flush=True)
            time.sleep(MONGO_RECONNECT_SECONDS)


def process_entry(message_id, fields):
    try:
        payload = json.loads(fields["payload"])
        return CanonicalTelemetry.model_validate(payload)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        print(f"Rejected Redis message {message_id}: {exc}", flush=True)
        return None


def telemetry_filter(record: CanonicalTelemetry):
    return {
        "turbine_id": record.turbine_id,
        "timestamp": record.timestamp,
        "source_row": record.source_row,
    }


def persist_record(collection, record: CanonicalTelemetry):
    filter_doc = telemetry_filter(record)
    document = record.model_dump(mode="python")
    dt_hours = document.pop("dt_hours")
    update = {
        "$set": document,
        "$setOnInsert": {"dt_hours": dt_hours},
    }
    try:
        result = collection.update_one(filter_doc, update, upsert=True)
        if not result.acknowledged:
            raise PyMongoError("MongoDB did not acknowledge the telemetry write")
    except DuplicateKeyError:
        result = collection.update_one(filter_doc, update, upsert=False)
        if not result.acknowledged:
            raise PyMongoError("MongoDB did not acknowledge the telemetry write")
        if result.matched_count == 0:
            raise


def failed_bulk_indexes(error: BulkWriteError, batch_size: int):
    details = error.details or {}
    write_errors = details.get("writeErrors")
    if (
        details.get("writeConcernErrors")
        or details.get("writeConcernError")
        or not isinstance(write_errors, list)
        or not write_errors
    ):
        return set(range(batch_size))

    failed_indexes = set()
    for write_error in write_errors:
        index = write_error.get("index")
        if not isinstance(index, int) or index < 0 or index >= batch_size:
            return set(range(batch_size))
        failed_indexes.add(index)
    return failed_indexes


def flush_batch(redis_client, collection, batch):
    if not batch:
        return []

    STORAGE_BATCHES.inc()
    write_started_at = time.perf_counter()
    operations = []
    for _, record in batch:
        document = record.model_dump(mode="python")
        dt_hours = document.pop("dt_hours")
        operations.append(
            UpdateOne(
                telemetry_filter(record),
                {
                    "$set": document,
                    "$setOnInsert": {"dt_hours": dt_hours},
                },
                upsert=True,
            )
        )

    failed_indexes = set()
    bulk_write_started_at = time.perf_counter()
    try:
        result = collection.bulk_write(operations, ordered=False)
        if result.acknowledged:
            successful_indexes = set(range(len(batch)))
        else:
            failed_indexes = set(range(len(batch)))
            successful_indexes = set()
    except BulkWriteError as exc:
        failed_indexes = failed_bulk_indexes(exc, len(batch))
        successful_indexes = set(range(len(batch))) - failed_indexes
        print(
            f"MongoDB bulk write had {len(failed_indexes)} failed or uncertain "
            "operations; retrying them individually",
            flush=True,
        )
    except PyMongoError as exc:
        failed_indexes = set(range(len(batch)))
        successful_indexes = set()
        print(
            f"MongoDB bulk write failed: {exc}; retrying all operations individually",
            flush=True,
        )
    finally:
        MONGO_BULK_WRITE_DURATION.observe(
            time.perf_counter() - bulk_write_started_at
        )

    for index in failed_indexes:
        message_id, record = batch[index]
        MONGO_FALLBACK_OPERATIONS.inc()
        try:
            persist_record(collection, record)
            successful_indexes.add(index)
        except PyMongoError as exc:
            MONGO_WRITE_FAILURES.inc()
            print(
                f"MongoDB write failed for Redis message {message_id}: {exc}; "
                "leaving it pending",
                flush=True,
            )

    MONGO_UPSERTS.inc(len(successful_indexes))
    write_duration_ms = (time.perf_counter() - write_started_at) * 1000
    successful_ids = []
    if len(successful_indexes) == len(batch):
        successful_ids = [batch[index][0] for index in sorted(successful_indexes)]
    else:
        print(
            "MongoDB did not confirm the entire batch; leaving all Redis "
            "messages pending",
            flush=True,
        )
    acknowledge_entries(redis_client, successful_ids)
    pending_count = redis_client.xpending(
        REDIS_STREAM,
        REDIS_CONSUMER_GROUP,
    ).get("pending", 0)
    print(
        f"Storage batch records={len(batch)} persisted={len(successful_indexes)} "
        f"write_ms={write_duration_ms:.1f} PEL_pending={pending_count} "
        f"consumer={REDIS_CONSUMER_NAME}",
        flush=True,
    )
    return successful_ids


def track_confirmed_entries(confirmed_message_ids, message_ids):
    confirmed_set = set(confirmed_message_ids)
    for message_id in message_ids:
        if message_id not in confirmed_set:
            confirmed_message_ids.append(message_id)
            confirmed_set.add(message_id)


def process_oldest_entries(redis_client, collection, confirmed_message_ids):
    if redis_client.xlen(REDIS_STREAM) <= REDIS_STREAM_MAX_LEN:
        return False

    entries = redis_client.xrange(
        REDIS_STREAM,
        min="-",
        max="+",
        count=BATCH_SIZE,
    )
    if not entries:
        return False

    batch = []
    for message_id, fields in entries:
        record = process_entry(message_id, fields)
        if record is None:
            break
        batch.append((message_id, record))
    if not batch:
        return False

    successful_ids = flush_batch(redis_client, collection, batch)
    track_confirmed_entries(confirmed_message_ids, successful_ids)
    if len(successful_ids) != len(batch):
        return False

    delete_confirmed_entries(redis_client, confirmed_message_ids)
    return True


def main():
    start_http_server(METRICS_PORT)
    print(f"Storage metrics listening on :{METRICS_PORT}", flush=True)
    redis_client = connect_redis()
    mongo_client = connect_mongo()
    collection = mongo_client[MONGO_DATABASE][MONGO_COLLECTION]
    collection.create_index(
        [("turbine_id", 1), ("timestamp", 1), ("source_row", 1)],
        unique=True,
    )
    collection.create_index([("timestamp", 1), ("turbine_id", 1)])
    collection.create_index(
        [("timestamp", -1), ("turbine_id", 1), ("source_row", -1)]
    )
    print(f"Storage consumer started: {REDIS_CONSUMER_NAME}", flush=True)
    claim_cursor = "0-0"
    batch = []
    confirmed_message_ids = []
    batch_started_at = None
    next_metrics_refresh = 0.0

    while True:
        try:
            try:
                redis_client.xgroup_create(
                    REDIS_STREAM,
                    REDIS_CONSUMER_GROUP,
                    id="0",
                    mkstream=True,
                )
            except redis.ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise

            if time.monotonic() >= next_metrics_refresh:
                update_stream_metrics(redis_client)
                next_metrics_refresh = time.monotonic() + METRICS_REFRESH_SECONDS

            if confirmed_message_ids:
                delete_confirmed_entries(redis_client, confirmed_message_ids)

            if batch and batch_started_at is not None:
                elapsed = time.monotonic() - batch_started_at
                if len(batch) >= BATCH_SIZE or elapsed >= BATCH_FLUSH_SECONDS:
                    successful_ids = flush_batch(redis_client, collection, batch)
                    track_confirmed_entries(
                        confirmed_message_ids,
                        successful_ids,
                    )
                    batch.clear()
                    batch_started_at = None
                    delete_confirmed_entries(redis_client, confirmed_message_ids)
                    continue

            if not batch and process_oldest_entries(
                redis_client,
                collection,
                confirmed_message_ids,
            ):
                continue

            remaining_capacity = BATCH_SIZE - len(batch)
            if remaining_capacity > 0:
                claimed = redis_client.xautoclaim(
                    REDIS_STREAM,
                    REDIS_CONSUMER_GROUP,
                    REDIS_CONSUMER_NAME,
                    min_idle_time=REDIS_PENDING_IDLE_MS,
                    start_id=claim_cursor,
                    count=min(REDIS_CLAIM_COUNT, remaining_capacity),
                )
                claim_cursor = claimed[0]
                REDIS_RECLAIMED_MESSAGES.inc(len(claimed[1]))
                for message_id, fields in claimed[1]:
                    record = process_entry(message_id, fields)
                    if record is not None:
                        if not batch:
                            batch_started_at = time.monotonic()
                        batch.append((message_id, record))

            if len(batch) >= BATCH_SIZE:
                continue

            read_count = min(REDIS_READ_COUNT, BATCH_SIZE - len(batch))
            if batch and batch_started_at is not None:
                remaining_ms = math.ceil(
                    (BATCH_FLUSH_SECONDS - (time.monotonic() - batch_started_at))
                    * 1000
                )
                if remaining_ms <= 0:
                    continue
                block_ms = min(REDIS_BLOCK_MS, remaining_ms)
            else:
                block_ms = REDIS_BLOCK_MS

            messages = redis_client.xreadgroup(
                REDIS_CONSUMER_GROUP,
                REDIS_CONSUMER_NAME,
                {REDIS_STREAM: ">"},
                count=read_count,
                block=block_ms,
            )
            for _, entries in messages:
                for message_id, fields in entries:
                    record = process_entry(message_id, fields)
                    if record is not None:
                        if not batch:
                            batch_started_at = time.monotonic()
                        batch.append((message_id, record))
        except (redis.RedisError, PyMongoError) as exc:
            print(f"Pipeline unavailable: {exc}; reconnecting", flush=True)
            time.sleep(REDIS_RECONNECT_SECONDS)
            redis_client = connect_redis()
            mongo_client = connect_mongo()
            collection = mongo_client[MONGO_DATABASE][MONGO_COLLECTION]

if __name__ == "__main__":
    main()
