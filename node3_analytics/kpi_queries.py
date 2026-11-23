import math
import os
from datetime import datetime, timezone
from typing import Optional

from pymongo import MongoClient
from pymongo.collection import Collection
from pydantic import BaseModel, ConfigDict, Field, field_validator


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


MONGO_HOST = required("MONGO_HOST")
MONGO_PORT = int(required("MONGO_PORT"))
MONGO_DATABASE = required("MONGO_DATABASE")
MONGO_COLLECTION = required("MONGO_COLLECTION")
ENERGY_MODE = os.getenv("ENERGY_MODE", "incremental")
if ENERGY_MODE not in {"incremental", "cumulative"}:
    raise RuntimeError("ENERGY_MODE must be incremental or cumulative")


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


def get_collection() -> Collection:
    client = MongoClient(
        host=MONGO_HOST,
        port=MONGO_PORT,
        serverSelectionTimeoutMS=5000,
    )
    return client[MONGO_DATABASE][MONGO_COLLECTION]


def turbine_match(turbine_id: str) -> dict:
    return {} if turbine_id == "All" else {"turbine_id": turbine_id}


def average_wind_speed(collection: Collection, turbine_id: str, unit: str):
    if unit not in {"minute", "hour", "day"}:
        raise ValueError("time unit must be minute, hour, or day")
    pipeline = [
        {"$match": turbine_match(turbine_id)},
        {
            "$match": {
                "wind_speed_ms": {"$type": "number", "$nin": [None]},
            }
        },
        {
            "$set": {
                "bucket": {
                    "$dateTrunc": {
                        "date": "$timestamp",
                        "unit": unit,
                        "timezone": "UTC",
                    }
                }
            }
        },
        {
            "$group": {
                "_id": {
                    "turbine_id": "$turbine_id",
                    "bucket": "$bucket",
                },
                "average_wind_speed_ms": {"$avg": "$wind_speed_ms"},
                "record_count": {"$sum": 1},
            }
        },
        {"$sort": {"_id.bucket": 1, "_id.turbine_id": 1}},
        {
            "$project": {
                "_id": 0,
                "turbine_id": "$_id.turbine_id",
                "bucket": "$_id.bucket",
                "average_wind_speed_ms": 1,
                "record_count": 1,
            }
        },
    ]
    return list(collection.aggregate(pipeline))


def production_efficiency(collection: Collection, turbine_id: str, unit: str):
    if unit not in {"minute", "hour", "day"}:
        raise ValueError("time unit must be minute, hour, or day")
    pipeline = [
        {"$match": turbine_match(turbine_id)},
        {
            "$match": {
                "power_kw": {"$type": "number", "$nin": [None]},
                "wind_speed_ms": {"$type": "number", "$nin": [None]},
            }
        },
        {
            "$match": {
                "$expr": {"$gt": ["$wind_speed_ms", 0]},
            }
        },
        {
            "$set": {
                "efficiency": {"$divide": ["$power_kw", "$wind_speed_ms"]},
                "bucket": {
                    "$dateTrunc": {
                        "date": "$timestamp",
                        "unit": unit,
                        "timezone": "UTC",
                    }
                },
            }
        },
        {
            "$group": {
                "_id": {
                    "turbine_id": "$turbine_id",
                    "bucket": "$bucket",
                },
                "average_efficiency_kw_per_ms": {"$avg": "$efficiency"},
                "record_count": {"$sum": 1},
            }
        },
        {"$sort": {"_id.bucket": 1, "_id.turbine_id": 1}},
        {
            "$project": {
                "_id": 0,
                "turbine_id": "$_id.turbine_id",
                "bucket": "$_id.bucket",
                "average_efficiency_kw_per_ms": 1,
                "record_count": 1,
            }
        },
    ]
    return list(collection.aggregate(pipeline))


def daily_energy(collection: Collection, turbine_id: str):
    match = turbine_match(turbine_id)
    match["energy_produced_kwh"] = {"$type": "number", "$nin": [None]}
    if ENERGY_MODE == "incremental":
        pipeline = [
            {"$match": match},
            {
                "$set": {
                    "day": {
                        "$dateTrunc": {
                            "date": "$timestamp",
                            "unit": "day",
                            "timezone": "UTC",
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": {
                        "turbine_id": "$turbine_id",
                        "day": "$day",
                    },
                    "daily_energy_kwh": {"$sum": "$energy_produced_kwh"},
                }
            },
        ]
    else:
        pipeline = [
            {"$match": match},
            {
                "$set": {
                    "day": {
                        "$dateTrunc": {
                            "date": "$timestamp",
                            "unit": "day",
                            "timezone": "UTC",
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": {
                        "turbine_id": "$turbine_id",
                        "day": "$day",
                    },
                    "minimum_energy_kwh": {"$min": "$energy_produced_kwh"},
                    "maximum_energy_kwh": {"$max": "$energy_produced_kwh"},
                }
            },
            {
                "$set": {
                    "daily_energy_kwh": {
                        "$subtract": [
                            "$maximum_energy_kwh",
                            "$minimum_energy_kwh",
                        ]
                    }
                }
            },
        ]
    pipeline.extend([
        {"$sort": {"_id.day": 1, "_id.turbine_id": 1}},
        {
            "$project": {
                "_id": 0,
                "turbine_id": "$_id.turbine_id",
                "day": "$_id.day",
                "daily_energy_kwh": 1,
            }
        },
    ])
    return list(collection.aggregate(pipeline))


def total_energy(collection: Collection, turbine_id: str = "All"):
    match = {} if turbine_id == "All" else {"turbine_id": turbine_id}
    match["energy_produced_kwh"] = {"$type": "number", "$nin": [None]}
    if ENERGY_MODE == "incremental":
        pipeline = [
            {"$match": match},
            {
                "$group": {
                    "_id": "$turbine_id",
                    "total_energy_kwh": {"$sum": "$energy_produced_kwh"},
                }
            },
        ]
    else:
        pipeline = [
            {"$match": match},
            {
                "$group": {
                    "_id": "$turbine_id",
                    "minimum_energy_kwh": {"$min": "$energy_produced_kwh"},
                    "maximum_energy_kwh": {"$max": "$energy_produced_kwh"},
                }
            },
            {
                "$set": {
                    "total_energy_kwh": {
                        "$subtract": [
                            "$maximum_energy_kwh",
                            "$minimum_energy_kwh",
                        ]
                    }
                }
            },
        ]
    pipeline.extend([
        {"$sort": {"_id": 1}},
        {
            "$project": {
                "_id": 0,
                "turbine_id": "$_id",
                "total_energy_kwh": 1,
            }
        },
    ])
    return list(collection.aggregate(pipeline))


def latest_readings(collection: Collection):
    pipeline = [
        {"$sort": {"timestamp": -1}},
        {
            "$group": {
                "_id": "$turbine_id",
                "record": {"$first": "$$ROOT"},
            }
        },
        {"$sort": {"_id": 1}},
    ]
    readings = []
    for document in collection.aggregate(pipeline):
        #record = document["record"]
        # covert to dict and remove the _id field, which is not part of the CanonicalTelemetry model
        record = dict(document["record"])
        record.pop("_id", None)
        try:
            canonical = CanonicalTelemetry.model_validate(record)
            readings.append(canonical.model_dump(mode="python"))
        except ValueError as exc:
            print(f"Rejected malformed stored record for {record.get('turbine_id')}: {exc}")
    return readings
