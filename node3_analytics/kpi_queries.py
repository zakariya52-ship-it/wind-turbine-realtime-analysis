import os
import time
from datetime import datetime, time as datetime_time, timedelta, timezone
from functools import lru_cache

from pymongo import MongoClient
from pymongo.collection import Collection


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


MONGO_HOST = required("MONGO_HOST")
MONGO_PORT = int(required("MONGO_PORT"))
MONGO_DATABASE = required("MONGO_DATABASE")
MONGO_COLLECTION = required("MONGO_COLLECTION")
ANALYTICS_BATCH_LIMIT = int(os.getenv("ANALYTICS_BATCH_LIMIT", "1000"))
ANALYTICS_TREND_POINT_LIMIT = int(
    os.getenv("ANALYTICS_TREND_POINT_LIMIT", "1000")
)
MONGO_CONNECT_TIMEOUT_MS = int(os.getenv("MONGO_CONNECT_TIMEOUT_MS", "5000"))
if ANALYTICS_BATCH_LIMIT < 1:
    raise RuntimeError("ANALYTICS_BATCH_LIMIT must be greater than zero")
if ANALYTICS_TREND_POINT_LIMIT < 1:
    raise RuntimeError("ANALYTICS_TREND_POINT_LIMIT must be greater than zero")

TURBINES = ("T101", "T102", "T103")
TREND_POINT_LIMIT = min(ANALYTICS_BATCH_LIMIT, ANALYTICS_TREND_POINT_LIMIT, 1000)
WINDOW_BUCKETS = {
    5: ("second", 5),
    15: ("second", 10),
    60: ("minute", 1),
    1440: ("minute", 15),
}


@lru_cache(maxsize=1)
def get_collection() -> Collection:
    client = MongoClient(
        host=MONGO_HOST,
        port=MONGO_PORT,
        serverSelectionTimeoutMS=MONGO_CONNECT_TIMEOUT_MS,
    )
    return client[MONGO_DATABASE][MONGO_COLLECTION]


def time_window_match(
    turbine_id: str = "All",
    window_minutes: int | None = None,
) -> dict:
    match = {}
    if turbine_id != "All":
        if turbine_id not in TURBINES:
            raise ValueError(f"Unknown turbine_id: {turbine_id}")
        match["turbine_id"] = turbine_id
    if window_minutes is not None:
        if window_minutes not in WINDOW_BUCKETS:
            raise ValueError("window_minutes must be 5, 15, 60, or 1440")
        now = datetime.now(timezone.utc)
        match["timestamp"] = {
            "$gte": now - timedelta(minutes=window_minutes),
            "$lt": now,
        }
    return match


def run_aggregation(collection: Collection, pipeline: list[dict], query_name: str):
    started_at = time.perf_counter()
    rows = list(
        collection.aggregate(
            pipeline,
            batchSize=ANALYTICS_BATCH_LIMIT,
        )
    )
    duration_ms = (time.perf_counter() - started_at) * 1000
    print(
        f"Analytics query={query_name} rows={len(rows)} "
        f"duration_ms={duration_ms:.1f}",
        flush=True,
    )
    return rows


def lifetime_energy_exported(collection: Collection) -> float:
    rows = run_aggregation(
        collection,
        [
            {
                "$group": {
                    "_id": None,
                    "lifetime_energy_kwh": {
                        "$sum": {
                            "$multiply": [
                                {"$ifNull": ["$active_power_kw", 0]},
                                {"$ifNull": ["$dt_hours", 0]},
                            ]
                        }
                    },
                }
            }
        ],
        "lifetime_energy_exported",
    )
    return float(rows[0]["lifetime_energy_kwh"]) if rows else 0.0


def fleet_availability(collection: Collection) -> dict:
    fleet_size = len(TURBINES)
    rows = run_aggregation(
        collection,
        [
            {"$match": {"turbine_id": {"$in": list(TURBINES)}}},
            {"$sort": {"timestamp": -1, "source_row": -1}},
            {
                "$group": {
                    "_id": "$turbine_id",
                    "latest": {"$first": "$$ROOT"},
                }
            },
            {
                "$group": {
                    "_id": None,
                    "generating": {
                        "$sum": {
                            "$cond": [
                                {"$eq": ["$latest.power_state", "generating"]},
                                1,
                                0,
                            ]
                        }
                    },
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "generating": 1,
                    "total": {"$literal": fleet_size},
                    "availability_pct": {
                        "$multiply": [
                            {"$divide": ["$generating", fleet_size]},
                            100,
                        ]
                    },
                }
            },
        ],
        "fleet_availability",
    )
    return rows[0] if rows else {
        "generating": 0,
        "total": fleet_size,
        "availability_pct": 0.0,
    }


def capacity_factor_summary(
    collection: Collection,
    window_minutes: int,
    turbine_id: str = "All",
) -> dict:
    rows = run_aggregation(
        collection,
        [
            {"$match": time_window_match(turbine_id, window_minutes)},
            {
                "$facet": {
                    "fleet": [
                        {
                            "$group": {
                                "_id": None,
                                "average": {"$avg": "$capacity_factor_instant"},
                            }
                        }
                    ],
                    "by_turbine": [
                        {
                            "$group": {
                                "_id": "$turbine_id",
                                "average": {"$avg": "$capacity_factor_instant"},
                            }
                        },
                        {"$sort": {"_id": 1}},
                        {"$limit": min(ANALYTICS_BATCH_LIMIT, len(TURBINES))},
                    ],
                }
            },
        ],
        "capacity_factor_summary",
    )
    result = rows[0] if rows else {"fleet": [], "by_turbine": []}
    fleet_rows = result.get("fleet", [])
    return {
        "fleet_average": (
            float(fleet_rows[0]["average"])
            if fleet_rows and fleet_rows[0].get("average") is not None
            else 0.0
        ),
        "by_turbine": {
            row["_id"]: float(row["average"])
            for row in result.get("by_turbine", [])
            if row.get("_id") is not None and row.get("average") is not None
        },
    }


def recent_telemetry(
    collection: Collection,
    turbine_id: str,
    window_minutes: int,
) -> list[dict]:
    bucket_unit, bucket_size = WINDOW_BUCKETS.get(window_minutes, (None, None))
    if bucket_unit is None:
        raise ValueError("window_minutes must be 5, 15, 60, or 1440")
    return run_aggregation(
        collection,
        [
            {"$match": time_window_match(turbine_id, window_minutes)},
            {
                "$set": {
                    "bucket": {
                        "$dateTrunc": {
                            "date": "$timestamp",
                            "unit": bucket_unit,
                            "binSize": bucket_size,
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
                    "active_power_kw": {"$avg": "$active_power_kw"},
                    "wind_speed_ms": {"$avg": "$wind_speed_ms"},
                }
            },
            {"$sort": {"_id.bucket": 1, "_id.turbine_id": 1}},
            {"$limit": TREND_POINT_LIMIT},
            {
                "$project": {
                    "_id": 0,
                    "turbine_id": "$_id.turbine_id",
                    "timestamp": "$_id.bucket",
                    "active_power_kw": 1,
                    "wind_speed_ms": 1,
                }
            },
        ],
        "recent_telemetry",
    )


def daily_energy(collection: Collection) -> dict[str, float]:
    now = datetime.now(timezone.utc)
    start_of_day = datetime.combine(now.date(), datetime_time.min, timezone.utc)
    rows = run_aggregation(
        collection,
        [
            {
                "$match": {
                    "timestamp": {"$gte": start_of_day, "$lt": now},
                    "turbine_id": {"$in": list(TURBINES)},
                }
            },
            {
                "$group": {
                    "_id": "$turbine_id",
                    "daily_energy_kwh": {
                        "$sum": {
                            "$multiply": [
                                {"$ifNull": ["$active_power_kw", 0]},
                                {"$ifNull": ["$dt_hours", 0]},
                            ]
                        }
                    },
                }
            },
            {"$sort": {"_id": 1}},
            {"$limit": min(ANALYTICS_BATCH_LIMIT, len(TURBINES))},
        ],
        "daily_energy",
    )
    return {
        row["_id"]: float(row.get("daily_energy_kwh", 0.0))
        for row in rows
        if row.get("_id") is not None
    }


def production_efficiency_summary(
    collection: Collection,
    window_minutes: int,
) -> dict[str, float]:
    rows = run_aggregation(
        collection,
        [
            {"$match": time_window_match("All", window_minutes)},
            {
                "$group": {
                    "_id": "$turbine_id",
                    "average_efficiency": {"$avg": "$production_efficiency"},
                }
            },
            {"$sort": {"_id": 1}},
            {"$limit": min(ANALYTICS_BATCH_LIMIT, len(TURBINES))},
        ],
        "production_efficiency_summary",
    )
    return {
        row["_id"]: float(row["average_efficiency"])
        for row in rows
        if row.get("_id") is not None and row.get("average_efficiency") is not None
    }


def latest_readings(collection: Collection) -> list[dict]:
    return run_aggregation(
        collection,
        [
            {"$sort": {"timestamp": -1, "source_row": -1}},
            {
                "$group": {
                    "_id": "$turbine_id",
                    "record": {"$first": "$$ROOT"},
                }
            },
            {"$replaceRoot": {"newRoot": "$record"}},
            {
                "$set": {
                    "age_seconds": {
                        "$divide": [
                            {"$subtract": ["$$NOW", "$timestamp"]},
                            1000,
                        ]
                    }
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "turbine_id": 1,
                    "timestamp": 1,
                    "wind_speed_ms": 1,
                    "raw_power_kw": 1,
                    "active_power_kw": 1,
                    "power_state": 1,
                    "capacity_factor_instant": 1,
                    "anomaly_type": 1,
                    "severity": 1,
                    "risk_score": 1,
                    "age_seconds": 1,
                }
            },
            {"$sort": {"turbine_id": 1}},
            {"$limit": min(ANALYTICS_BATCH_LIMIT, len(TURBINES))},
        ],
        "latest_readings",
    )


def latest_anomalies(collection: Collection) -> list[dict]:
    return run_aggregation(
        collection,
        [
            {
                "$match": {
                    "anomaly_type": {"$nin": [None, ""]},
                    "severity": {"$nin": [None, "None", ""]},
                    "turbine_id": {"$in": list(TURBINES)},
                }
            },
            {"$sort": {"timestamp": -1, "source_row": -1}},
            {
                "$group": {
                    "_id": "$turbine_id",
                    "record": {"$first": "$$ROOT"},
                }
            },
            {"$replaceRoot": {"newRoot": "$record"}},
            {
                "$set": {
                    "age_seconds": {
                        "$divide": [
                            {"$subtract": ["$$NOW", "$timestamp"]},
                            1000,
                        ]
                    }
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "turbine_id": 1,
                    "timestamp": 1,
                    "anomaly_type": 1,
                    "severity": 1,
                    "risk_score": 1,
                    "age_seconds": 1,
                }
            },
            {"$sort": {"turbine_id": 1}},
            {"$limit": min(ANALYTICS_BATCH_LIMIT, len(TURBINES))},
        ],
        "latest_anomalies",
    )
