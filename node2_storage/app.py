import json
import math
import os
import time
from datetime import datetime, timezone
from typing import Optional

import redis
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from pydantic import BaseModel, ConfigDict, Field, field_validator


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


REDIS_HOST = required("REDIS_HOST")
REDIS_PORT = int(required("REDIS_PORT"))
REDIS_STREAM = required("REDIS_STREAM")
REDIS_CONSUMER_GROUP = required("REDIS_CONSUMER_GROUP")
REDIS_CONSUMER_NAME = required("REDIS_CONSUMER_NAME")
REDIS_BLOCK_MS = int(required("REDIS_BLOCK_MS"))
MONGO_HOST = required("MONGO_HOST")
MONGO_PORT = int(required("MONGO_PORT"))
MONGO_DATABASE = required("MONGO_DATABASE")
MONGO_COLLECTION = required("MONGO_COLLECTION")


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


def connect_redis():
    while True:
        try:
            client = redis.Redis(
                host=REDIS_HOST,
                port=REDIS_PORT,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=(REDIS_BLOCK_MS / 1000) + 10,
            )
            client.ping()
            return client
        except redis.RedisError as exc:
            print(f"Redis unavailable: {exc}; retrying", flush=True)
            time.sleep(5)


def connect_mongo():
    while True:
        try:
            client = MongoClient(
                host=MONGO_HOST,
                port=MONGO_PORT,
                serverSelectionTimeoutMS=5000,
            )
            client.admin.command("ping")
            return client
        except PyMongoError as exc:
            print(f"MongoDB unavailable: {exc}; retrying", flush=True)
            time.sleep(5)


def main():
    redis_client = connect_redis()
    mongo_client = connect_mongo()
    collection = mongo_client[MONGO_DATABASE][MONGO_COLLECTION]
    collection.create_index([("turbine_id", 1), ("timestamp", -1)])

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

            messages = redis_client.xreadgroup(
                REDIS_CONSUMER_GROUP,
                REDIS_CONSUMER_NAME,
                {REDIS_STREAM: ">"},
                count=100,
                block=REDIS_BLOCK_MS,
            )
            for _, entries in messages:
                for message_id, fields in entries:
                    try:
                        payload = json.loads(fields["payload"])
                        record = CanonicalTelemetry.model_validate(payload)
                        collection.update_one(
                            {
                                "turbine_id": record.turbine_id,
                                "timestamp": record.timestamp,
                                "source_row": record.source_row,
                            },
                            {"$set": record.model_dump(mode="python")},
                            upsert=True,
                        )
                        redis_client.xack(
                            REDIS_STREAM,
                            REDIS_CONSUMER_GROUP,
                            message_id,
                        )
                    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                        print(
                            f"Rejected Redis message {message_id}: {exc}",
                            flush=True,
                        )
                        redis_client.xack(
                            REDIS_STREAM,
                            REDIS_CONSUMER_GROUP,
                            message_id,
                        )
        except (redis.RedisError, PyMongoError) as exc:
            print(f"Pipeline unavailable: {exc}; reconnecting", flush=True)
            time.sleep(5)
            redis_client = connect_redis()
            mongo_client = connect_mongo()
            collection = mongo_client[MONGO_DATABASE][MONGO_COLLECTION]


if __name__ == "__main__":
    main()
