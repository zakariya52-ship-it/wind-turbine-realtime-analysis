import os

import pandas as pd
import streamlit as st
from streamlit_autorefresh import st_autorefresh
from pymongo.errors import PyMongoError

from kpi_queries import (
    average_wind_speed,
    daily_energy,
    get_collection,
    latest_readings,
    production_efficiency,
    total_energy,
)


st.set_page_config(
    page_title="Wind Farm Real-Time Operations",
    layout="wide",
)

st.title("Wind Turbine Real-Time Analytics")

st.sidebar.header("Dashboard Controls")
auto_refresh = st.sidebar.toggle("Auto-refresh", value=True)
try:
    configured_interval = int(os.getenv("STREAMLIT_REFRESH_INTERVAL", "5"))
except ValueError:
    configured_interval = 5
refresh_interval = st.sidebar.selectbox(
    "Refresh interval",
    options=[3, 5, 10],
    index=[3, 5, 10].index(configured_interval if configured_interval in [3, 5, 10] else 5),
)
turbine_filter = st.sidebar.selectbox(
    "Turbine",
    options=["All", "T101", "T102", "T103"],
)
time_unit = st.sidebar.selectbox(
    "KPI 1 / KPI 2 time unit",
    options=["minute", "hour", "day"],
)

if auto_refresh:
    st_autorefresh(interval=refresh_interval * 1000, key="telemetry-refresh")


def safe_frame(rows: list[dict], columns: list[str]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=columns)
    frame = pd.DataFrame(rows)
    for column in columns:
        if column not in frame:
            frame[column] = None
    return frame


try:
    collection = get_collection()
    collection.database.command("ping")

    totals = total_energy(collection, "All")
    total_frame = safe_frame(
        totals,
        ["turbine_id", "total_energy_kwh"],
    )
    farm_total = float(total_frame["total_energy_kwh"].sum()) if not total_frame.empty else 0.0
    latest = latest_readings(collection)
    latest_by_turbine = {row["turbine_id"]: row for row in latest}

    summary = st.columns(2 + len(["T101", "T102", "T103"]))
    summary[0].metric("Total Farm Energy Exported", f"{farm_total:,.2f} kWh")
    summary[1].metric("Active Turbines", str(len(latest_by_turbine)))

    for index, turbine_id in enumerate(["T101", "T102", "T103"], start=2):
        reading = latest_by_turbine.get(turbine_id)
        if reading:
            wind = reading["wind_speed_ms"]
            power = reading["power_kw"]
            wind_text = "null" if wind is None else f"{wind:.2f} m/s"
            power_text = "null" if power is None else f"{power:.2f} kW"
            summary[index].metric(
                f"{turbine_id} Latest",
                wind_text,
                power_text,
                delta_color="off",
            )
        else:
            summary[index].metric(f"{turbine_id} Latest", "No data", "No data")

    st.header("1. Average Wind Speed")
    wind_rows = average_wind_speed(collection, turbine_filter, time_unit)
    wind_frame = safe_frame(
        wind_rows,
        ["turbine_id", "bucket", "average_wind_speed_ms", "record_count"],
    )
    if not wind_frame.empty:
        chart_wind = wind_frame.pivot(
            index="bucket",
            columns="turbine_id",
            values="average_wind_speed_ms",
        ).sort_index()
        st.line_chart(chart_wind)
    else:
        st.info("No non-null wind-speed readings are available.")
    st.dataframe(wind_frame, use_container_width=True)

    st.header("2. Production Efficiency")
    efficiency_rows = production_efficiency(collection, turbine_filter, time_unit)
    efficiency_frame = safe_frame(
        efficiency_rows,
        [
            "turbine_id",
            "bucket",
            "average_efficiency_kw_per_ms",
            "record_count",
        ],
    )
    if not efficiency_frame.empty:
        chart_efficiency = efficiency_frame.pivot(
            index="bucket",
            columns="turbine_id",
            values="average_efficiency_kw_per_ms",
        ).sort_index()
        st.line_chart(chart_efficiency)
    else:
        st.info("No valid power and wind-speed pairs are available.")
    st.dataframe(efficiency_frame, use_container_width=True)

    st.header("3. Daily Energy Production")
    energy_rows = daily_energy(collection, turbine_filter)
    energy_frame = safe_frame(
        energy_rows,
        ["turbine_id", "day", "daily_energy_kwh"],
    )
    if not energy_frame.empty:
        chart_energy = energy_frame.pivot(
            index="day",
            columns="turbine_id",
            values="daily_energy_kwh",
        ).fillna(0).sort_index()
        st.bar_chart(chart_energy)
    else:
        st.info("No non-null energy readings are available.")
    st.dataframe(energy_frame, use_container_width=True)

    st.header("4. Total Energy Exported")
    breakdown = totals if turbine_filter == "All" else total_energy(collection, turbine_filter)
    breakdown_frame = safe_frame(
        breakdown,
        ["turbine_id", "total_energy_kwh"],
    )
    if not breakdown_frame.empty:
        chart_breakdown = breakdown_frame.set_index("turbine_id")[["total_energy_kwh"]]
        st.bar_chart(chart_breakdown)
    st.metric(
        "Overall Farm Total",
        f"{float(breakdown_frame['total_energy_kwh'].sum()) if not breakdown_frame.empty else 0.0:,.2f} kWh",
    )
    st.dataframe(breakdown_frame, use_container_width=True)

    st.header("Raw Cleaned Telemetry (Latest Records)")
    raw_frame = safe_frame(
        latest,
        [
            "turbine_id",
            "timestamp",
            "wind_speed_ms",
            "power_kw",
            "energy_produced_kwh",
            "grid_frequency_hz",
            "source_row",
        ],
    )
    st.dataframe(raw_frame, use_container_width=True)

except (PyMongoError, RuntimeError) as exc:
    st.error(f"Analytics storage is unavailable: {exc}")
