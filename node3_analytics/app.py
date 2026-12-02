import html
import os
from collections import defaultdict

import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots
from pymongo.errors import PyMongoError

from kpi_queries import (
    TURBINES,
    capacity_factor_summary,
    daily_energy,
    fleet_availability,
    get_collection,
    latest_anomalies,
    latest_readings,
    lifetime_energy_exported,
    production_efficiency_summary,
    recent_telemetry,
)


DISPLAY_NAMES = {
    "T101": "T-01",
    "T102": "T-02",
    "T103": "T-03",
}
DISPLAY_TO_TURBINE = {name: turbine for turbine, name in DISPLAY_NAMES.items()}
WINDOWS = {"5m": 5, "15m": 15, "1h": 60, "24h": 1440}
EQUALIZER_HEIGHTS = (32, 54, 41, 68, 46, 74, 58, 88, 52)

OFFLINE_AFTER_SECONDS = int(os.getenv("TURBINE_OFFLINE_AFTER_SECONDS", "120"))
if OFFLINE_AFTER_SECONDS < 10:
    raise RuntimeError("TURBINE_OFFLINE_AFTER_SECONDS must be at least 10")

st.set_page_config(
    page_title="Wind Farm NOC · Business Analytics",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    :root {
        color-scheme: dark;
        --canvas: #121417;
        --card: #1B1E23;
        --raised: #20242b;
        --border: #2A2E37;
        --muted: #8E95A2;
        --text: #F7F8FA;
        --cyan: #22D3EE;
        --green: #34D399;
        --amber: #FBBF24;
        --orange: #F97316;
        --red: #EF4444;
    }
    html, body, [data-testid="stAppViewContainer"], .stApp {
        height: 100vh;
        overflow: hidden;
        background: var(--canvas);
        color: var(--text);
    }
    [data-testid="stMainBlockContainer"] {
        box-sizing: border-box;
        width: 100%;
        max-width: 100%;
        height: 100vh;
        padding: .85rem 1.55rem;
        overflow: hidden;
    }
    [data-testid="stHeader"],
    [data-testid="stToolbar"],
    [data-testid="stDecoration"],
    [data-testid="stStatusWidget"],
    [data-testid="stSidebar"],
    footer {
        display: none !important;
    }
    [data-testid="stVerticalBlock"] { gap: .52rem; }
    [data-testid="stHorizontalBlock"] { gap: .7rem; }
    [data-testid="stVerticalBlockBorderWrapper"] {
        height: 100%;
        overflow: hidden;
        border: 1px solid var(--border);
        border-radius: 8px;
        background: var(--card);
        padding: .62rem .72rem;
    }
    [data-testid="stVerticalBlockBorderWrapper"] > div {
        height: 100%;
        overflow: hidden;
    }
    [data-testid="stSelectbox"] > div > div {
        min-height: 1.9rem;
        border-color: var(--border);
        border-radius: 6px;
        background: var(--raised);
    }
    [data-testid="stSelectbox"] label { display: none; }
    .noc-title {
        color: var(--text);
        font-size: 1.45rem;
        line-height: 1.12;
        font-weight: 800;
        letter-spacing: -.025em;
        white-space: nowrap;
        padding: .18rem 0 .45rem;
    }
    .inline-filters {
        display: flex;
        align-items: center;
        gap: .35rem;
        color: var(--muted);
        font-size: .64rem;
        letter-spacing: .04em;
    }
    .st-key-kpi-energy,
    .st-key-kpi-availability,
    .st-key-kpi-capacity { min-height: 4.85rem; }
    .kpi-label {
        color: var(--muted);
        font-size: .68rem;
        line-height: 1.15;
        font-weight: 750;
        letter-spacing: .065em;
        text-transform: uppercase;
        margin-bottom: .35rem;
    }
    .kpi-content {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: .45rem;
    }
    .kpi-value {
        color: var(--text);
        font-size: 1.88rem;
        line-height: 1;
        font-weight: 800;
        white-space: nowrap;
    }
    .kpi-value.green { color: var(--green); }
    .kpi-value.cyan { color: var(--cyan); }
    .kpi-unit {
        margin-left: .28rem;
        color: inherit;
        font-size: .72rem;
        font-weight: 650;
    }
    .availability-badge {
        display: inline-block;
        margin-left: .42rem;
        padding: .17rem .4rem;
        border-radius: 99px;
        background: #163829;
        color: var(--green);
        font-size: .62rem;
        vertical-align: middle;
    }
    .equalizer {
        height: 2rem;
        display: flex;
        align-items: flex-end;
        gap: 3px;
        padding-right: .1rem;
    }
    .equalizer span {
        display: block;
        width: 5px;
        height: var(--bar-height);
        border-radius: 1px 1px 0 0;
        background: var(--green);
        opacity: .9;
    }
    .capacity-track {
        width: 34%;
        min-width: 2.8rem;
        height: .85rem;
        overflow: hidden;
        border-radius: 3px;
        background: #262B34;
    }
    .capacity-fill {
        height: 100%;
        background: var(--cyan);
    }
    .section-heading {
        color: var(--text);
        font-size: .82rem;
        line-height: 1.1;
        font-weight: 800;
        letter-spacing: .045em;
        text-transform: uppercase;
        margin: .02rem 0 .12rem;
    }
    .overview-heading { margin-bottom: 1.8rem; }
    .station-heading { margin-top: 1.2rem; margin-bottom: 1.68rem; }
    .sidebar-heading { margin-bottom: 1.95rem; }
    .section-prefix { color: var(--muted); font-weight: 600; }
    .card-heading {
        color: var(--text);
        font-size: .76rem;
        line-height: 1.1;
        font-weight: 750;
        letter-spacing: .04em;
        text-transform: uppercase;
        margin: 0 0 .32rem;
    }
    .trend-meta {
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin: 0 0 .12rem;
        color: var(--muted);
        font-size: .63rem;
    }
    .trend-legend { display: flex; gap: .75rem; align-items: center; }
    .legend-mark {
        display: inline-block;
        width: 1.05rem;
        border-top: 2px solid currentColor;
        vertical-align: middle;
        margin-right: .22rem;
    }
    .trend-legend .power { color: var(--cyan); }
    .trend-legend .wind { color: var(--amber); }
    .trend-note { color: var(--muted); white-space: nowrap; }
    .health-layout {
        display: grid;
        grid-template-columns: 1.05fr .95fr;
        align-items: center;
        gap: .2rem;
    }
    .health-legend {
        display: grid;
        gap: .62rem;
        color: #D7DAE0;
        font-size: .7rem;
    }
    .health-legend-row {
        display: flex;
        align-items: center;
        gap: .36rem;
        white-space: nowrap;
    }
    .health-dot {
        width: .58rem;
        height: .58rem;
        border-radius: 2px;
        flex: 0 0 auto;
    }
    .capacity-summary {
        margin-top: .75rem;
        padding-top: .58rem;
        border-top: 1px solid var(--border);
    }
    .capacity-summary .kpi-label { margin-bottom: .22rem; }
    .capacity-summary strong {
        color: var(--text);
        font-size: 1.38rem;
        font-weight: 800;
    }
    .severity-row {
        display: grid;
        grid-template-columns: 3.65rem 1fr 1.15rem;
        align-items: center;
        gap: .42rem;
        margin: .62rem 0;
        color: #D7DAE0;
        font-size: .72rem;
    }
    .severity-track {
        height: .5rem;
        overflow: hidden;
        border-radius: 2px;
        background: #262B34;
    }
    .severity-fill { height: 100%; }
    .severity-count { text-align: right; font-weight: 750; }
    .alert-footer {
        margin-top: .65rem;
        color: var(--muted);
        font-size: .67rem;
    }
    .alerts-table {
        width: 100%;
        border-collapse: collapse;
        table-layout: fixed;
        font-size: .72rem;
    }
    .alerts-table th {
        padding: .4rem .24rem;
        border-bottom: 1px solid var(--border);
        color: var(--muted);
        text-align: left;
        font-size: .63rem;
        font-weight: 700;
        letter-spacing: .035em;
    }
    .alerts-table td {
        padding: .5rem .24rem;
        border-bottom: 1px solid #2A2E37;
        color: #E5E7EB;
        vertical-align: top;
        overflow-wrap: anywhere;
    }
    .alerts-table th:first-child, .alerts-table td:first-child { width: 18%; }
    .alerts-table th:nth-child(2), .alerts-table td:nth-child(2) { width: 35%; }
    .alerts-table th:nth-child(3), .alerts-table td:nth-child(3) { width: 15%; }
    .alerts-table th:last-child, .alerts-table td:last-child { width: 32%; }
    .risk-score { color: var(--red) !important; font-weight: 800; }
    .empty-note { color: var(--muted); font-size: .72rem; padding: .6rem 0; }
    .turbine-card-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin-bottom: .85rem;
    }
    .turbine-name {
        display: flex;
        align-items: center;
        gap: .48rem;
        color: var(--text);
        font-size: 1.05rem;
        font-weight: 800;
    }
    .turbine-icon { display: inline-flex; color: #C4C8D0; }
    .turbine-icon svg { width: 1.5rem; height: 1.5rem; }
    .status-badge {
        display: inline-block;
        padding: .28rem .58rem;
        border-radius: 99px;
        font-size: .62rem;
        line-height: 1;
        font-weight: 800;
        letter-spacing: .045em;
    }
    .status-badge.healthy { color: var(--green); background: #163829; }
    .status-badge.warning { color: var(--amber); background: #3A3017; }
    .status-badge.offline { color: var(--red); background: #3A2023; }
    .metric-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: .8rem .75rem;
        margin-bottom: .4rem;
    }
    .metric-label {
        color: var(--muted);
        font-size: .72rem;
        line-height: 1.2;
        margin-bottom: .18rem;
    }
    .metric-value {
        color: var(--text);
        font-size: 1.26rem;
        line-height: 1.12;
        font-weight: 800;
        white-space: nowrap;
    }
    .metric-value.power { color: var(--cyan); }
    .metric-value.wind { color: var(--amber); }
    [data-testid="stPlotlyChart"] { margin-top: -.25rem; }
    .st-key-dashboard-layout {
        height: calc(100vh - 12rem);
        margin-top: 2rem;
        min-height: 0;
    }
    .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] {
        height: 100%;
        min-height: 0;
        align-items: stretch;
    }
    .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
        height: 100%;
        min-height: 0;
    }
    .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:first-child > [data-testid="stVerticalBlock"] {
        display: grid;
        grid-template-rows: auto minmax(0, .88fr) auto minmax(0, 1fr);
        height: 100%;
        min-height: 0;
    }
    .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:first-child > [data-testid="stVerticalBlock"] > [data-testid="stHorizontalBlock"] {
        height: 100%;
        min-height: 0;
        align-items: stretch;
    }
    .st-key-trend-panel,
    .st-key-fleet-health-panel,
    .st-key-turbine-t101,
    .st-key-turbine-t102,
    .st-key-turbine-t103 {
        height: 100%;
        min-height: 0;
    }
    .st-key-trend-panel [data-testid="stVerticalBlockBorderWrapper"],
    .st-key-fleet-health-panel [data-testid="stVerticalBlockBorderWrapper"],
    .st-key-turbine-t101 [data-testid="stVerticalBlockBorderWrapper"],
    .st-key-turbine-t102 [data-testid="stVerticalBlockBorderWrapper"],
    .st-key-turbine-t103 [data-testid="stVerticalBlockBorderWrapper"] {
        height: 100%;
        min-height: 0;
    }
    .st-key-severity-panel { min-height: 27.1vh; }
    .st-key-risk-table-panel {
        min-height: 20.5vh;
        margin-top: .75rem;
    }
    @media (max-height: 640px) {
        [data-testid="stMainBlockContainer"] { padding: .25rem .9rem; }
        [data-testid="stVerticalBlock"] { gap: .2rem; }
        [data-testid="stHorizontalBlock"] { gap: .42rem; }
        [data-testid="stVerticalBlockBorderWrapper"] { padding: .32rem .48rem; }
        .st-key-dashboard-layout { height: auto; margin-top: 0; }
        .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] {
            height: auto;
        }
        .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
            height: auto;
        }
        .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:first-child > [data-testid="stVerticalBlock"] {
            display: block;
            height: auto;
        }
        .st-key-dashboard-layout > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:first-child > [data-testid="stVerticalBlock"] > [data-testid="stHorizontalBlock"] {
            height: auto;
        }
        .st-key-trend-panel,
        .st-key-fleet-health-panel,
        .st-key-turbine-t101,
        .st-key-turbine-t102,
        .st-key-turbine-t103 {
            height: auto;
        }
        .st-key-trend-panel [data-testid="stVerticalBlockBorderWrapper"],
        .st-key-fleet-health-panel [data-testid="stVerticalBlockBorderWrapper"],
        .st-key-turbine-t101 [data-testid="stVerticalBlockBorderWrapper"],
        .st-key-turbine-t102 [data-testid="stVerticalBlockBorderWrapper"],
        .st-key-turbine-t103 [data-testid="stVerticalBlockBorderWrapper"] {
            height: auto;
        }
        .st-key-severity-panel,
        .st-key-risk-table-panel { min-height: 0; }
        .st-key-risk-table-panel { margin-top: 0; }
        .st-key-trend-panel [data-testid="stPlotlyChart"] {
            transform: scaleY(.9);
            transform-origin: top;
            margin-bottom: -22px;
        }
        .st-key-turbine-t101 [data-testid="stPlotlyChart"],
        .st-key-turbine-t102 [data-testid="stPlotlyChart"],
        .st-key-turbine-t103 [data-testid="stPlotlyChart"] {
            transform: scaleY(.88);
            transform-origin: top;
            margin-bottom: -11px;
        }
        .section-heading,
        .station-heading,
        .sidebar-heading { margin: 0; }
        .turbine-card-head { margin-bottom: .42rem; }
        .metric-grid { gap: .36rem .45rem; margin-bottom: .2rem; }
        .metric-value { font-size: 1.05rem; }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

refresh_options = [2, 5, 10, 30]
default_refresh = int(os.getenv("STREAMLIT_REFRESH_INTERVAL", "5"))
if default_refresh not in refresh_options:
    raise RuntimeError(
        "STREAMLIT_REFRESH_INTERVAL must be one of 2, 5, 10, or 30 seconds"
    )

header = st.columns([2.4, 1.2, 1.2, 1.2], gap="small", vertical_alignment="center")
with header[0]:
    st.markdown(
        '<div class="noc-title">WIND FARM NOC · BUSINESS ANALYTICS</div>',
        unsafe_allow_html=True,
    )
    filters = st.columns([1.3, .8, .8], gap="small")
    with filters[0]:
        turbine_selection = st.selectbox(
            "TURBINE SCOPE",
            ["All Turbines", *DISPLAY_TO_TURBINE],
            label_visibility="collapsed",
            key="business-turbine-filter",
        )
    with filters[1]:
        selected_window = st.selectbox(
            "TIME WINDOW",
            list(WINDOWS),
            label_visibility="collapsed",
            key="business-time-window",
        )
    with filters[2]:
        refresh_interval = st.selectbox(
            "REFRESH",
            refresh_options,
            index=refresh_options.index(default_refresh),
            format_func=lambda seconds: f"{seconds}s",
            label_visibility="collapsed",
            key="business-refresh",
        )
metric_slots = [column.empty() for column in header[1:]]
dashboard_slot = st.empty()

selected_turbine = (
    "All"
    if turbine_selection == "All Turbines"
    else DISPLAY_TO_TURBINE[turbine_selection]
)
window_minutes = WINDOWS[selected_window]


def trend_figure(rows: list[dict]) -> go.Figure:
    visible_rows = [
        row
        for row in rows
        if selected_turbine == "All" or row["turbine_id"] == selected_turbine
    ]
    if selected_turbine == "All":
        grouped = defaultdict(lambda: {"power": [], "wind": []})
        for row in visible_rows:
            bucket = grouped[row["timestamp"]]
            if row.get("active_power_kw") is not None:
                bucket["power"].append(row["active_power_kw"])
            if row.get("wind_speed_ms") is not None:
                bucket["wind"].append(row["wind_speed_ms"])
        visible_rows = [
            {
                "timestamp": timestamp,
                "active_power_kw": (
                    sum(values["power"]) / len(values["power"])
                    if values["power"]
                    else None
                ),
                "wind_speed_ms": (
                    sum(values["wind"]) / len(values["wind"])
                    if values["wind"]
                    else None
                ),
            }
            for timestamp, values in sorted(grouped.items())
        ]

    figure = make_subplots(specs=[[{"secondary_y": True}]])
    figure.add_trace(
        go.Scatter(
            x=[row["timestamp"] for row in visible_rows],
            y=[row.get("active_power_kw") for row in visible_rows],
            name="Power kW",
            mode="lines",
            line={"color": "#22D3EE", "width": 2.5},
            fill="tozeroy",
            fillcolor="rgba(34, 211, 238, .08)",
            connectgaps=False,
            showlegend=False,
            hovertemplate="%{y:,.1f} kW<extra>Power kW</extra>",
        ),
        secondary_y=False,
    )
    figure.add_trace(
        go.Scatter(
            x=[row["timestamp"] for row in visible_rows],
            y=[row.get("wind_speed_ms") for row in visible_rows],
            name="Wind m/s",
            mode="lines",
            line={"color": "#FBBF24", "width": 2},
            connectgaps=False,
            showlegend=False,
            hovertemplate="%{y:.2f} m/s<extra>Wind m/s</extra>",
        ),
        secondary_y=True,
    )
    figure.update_layout(
        height=220,
        margin={"l": 8, "r": 8, "t": 12, "b": 4},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": "#AEB4BF", "size": 11},
        hovermode="x unified",
        showlegend=False,
    )
    figure.update_xaxes(
        showgrid=False,
        zeroline=False,
        tickfont={"size": 10, "color": "#8E95A2"},
        nticks=7,
        tickformat="%H:%M",
        title_text="Time window · 1000 point cap",
        title_font={"size": 10, "color": "#8E95A2"},
        title_standoff=2,
    )
    figure.update_yaxes(
        title_text="Power kW",
        secondary_y=False,
        showgrid=True,
        gridcolor="#262A33",
        zeroline=False,
        tickfont={"size": 10, "color": "#8E95A2"},
    )
    figure.update_yaxes(
        title_text="Wind m/s",
        secondary_y=True,
        showgrid=False,
        zeroline=False,
        tickfont={"size": 10, "color": "#8E95A2"},
    )
    return figure


def fleet_health_figure(healthy: int, at_risk: int, critical: int) -> go.Figure:
    total = max(1, healthy + at_risk + critical)
    availability = round(healthy / total * 100)
    figure = go.Figure(
        go.Pie(
            labels=["Healthy", "At-Risk", "Critical"],
            values=[healthy, at_risk, critical],
            hole=.72,
            sort=False,
            direction="clockwise",
            marker={
                "colors": ["#34D399", "#FBBF24", "#EF4444"],
                "line": {"color": "#1B1E23", "width": 2},
            },
            textinfo="none",
            hovertemplate="%{label}: %{value}<extra></extra>",
        )
    )
    figure.update_layout(
        height=195,
        margin={"l": 0, "r": 0, "t": 0, "b": 0},
        paper_bgcolor="rgba(0,0,0,0)",
        showlegend=False,
        annotations=[
            {
                "text": (
                    f"<b>{availability}%</b><br>"
                    "<span style='font-size:10px'>AVAILABLE</span>"
                ),
                "x": .5,
                "y": .5,
                "showarrow": False,
                "font": {"color": "#34D399", "size": 25},
            }
        ],
    )
    return figure


def sparkline_figure(rows: list[dict]) -> go.Figure:
    figure = make_subplots(specs=[[{"secondary_y": True}]])
    figure.add_trace(
        go.Scatter(
            x=[row["timestamp"] for row in rows],
            y=[row.get("active_power_kw") for row in rows],
            name="Power kW",
            mode="lines",
            line={"color": "#22D3EE", "width": 1.8},
            connectgaps=False,
            showlegend=False,
            hovertemplate="%{y:,.1f} kW<extra>Power kW</extra>",
        ),
        secondary_y=False,
    )
    figure.add_trace(
        go.Scatter(
            x=[row["timestamp"] for row in rows],
            y=[row.get("wind_speed_ms") for row in rows],
            name="Wind m/s",
            mode="lines",
            line={"color": "#FBBF24", "width": 1.5},
            connectgaps=False,
            showlegend=False,
            hovertemplate="%{y:.2f} m/s<extra>Wind m/s</extra>",
        ),
        secondary_y=True,
    )
    figure.update_layout(
        height=88,
        margin={"l": 30, "r": 28, "t": 2, "b": 18},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": "#8E95A2", "size": 8},
        hovermode="x",
    )
    figure.update_xaxes(
        showgrid=False,
        zeroline=False,
        tickfont={"size": 8, "color": "#8E95A2"},
        nticks=4,
        tickformat="%H:%M",
    )
    figure.update_yaxes(
        showgrid=True,
        gridcolor="#262A33",
        zeroline=False,
        tickfont={"size": 7, "color": "#8E95A2"},
        nticks=3,
        secondary_y=False,
    )
    figure.update_yaxes(
        showgrid=False,
        zeroline=False,
        tickfont={"size": 7, "color": "#8E95A2"},
        nticks=3,
        secondary_y=True,
    )
    return figure


def turbine_status(record: dict | None) -> dict:
    if record is None:
        return {
            "status": "OFFLINE",
            "severity": "Critical",
            "issue": "No telemetry",
            "risk": 100.0,
            "age_seconds": None,
        }

    age = max(0.0, float(record.get("age_seconds") or 0.0))
    power_state = record.get("power_state", "unavailable")
    severity = record.get("severity", "None")
    issue = record.get("anomaly_type")
    if age >= OFFLINE_AFTER_SECONDS:
        return {
            "status": "OFFLINE",
            "severity": "Critical",
            "issue": "Telemetry timeout",
            "risk": 100.0,
            "age_seconds": age,
        }
    if power_state == "unavailable":
        return {
            "status": "WARNING",
            "severity": severity if severity != "None" else "High",
            "issue": issue or "Power unavailable",
            "risk": float(record.get("risk_score") or 100.0),
            "age_seconds": age,
        }
    if power_state != "generating" or issue:
        return {
            "status": "WARNING",
            "severity": severity if severity != "None" else "Medium",
            "issue": issue or "Not generating",
            "risk": float(record.get("risk_score") or 0.0),
            "age_seconds": age,
        }
    return {
        "status": "HEALTHY",
        "severity": "None",
        "issue": "",
        "risk": float(record.get("risk_score") or 0.0),
        "age_seconds": age,
    }


def age_label(age_seconds: float | None) -> str:
    if age_seconds is None:
        return "No data"
    seconds = max(0, int(age_seconds))
    minutes, remainder = divmod(seconds, 60)
    if minutes:
        return f"{minutes}m {remainder}s ago"
    return f"{remainder}s ago"


def turbine_icon() -> str:
    return (
        '<span class="turbine-icon" aria-hidden="true"><svg viewBox="0 0 32 32" '
        'fill="none" stroke="currentColor" stroke-width="2.1" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="16" cy="12" r="1.7" fill="currentColor"/>'
        '<path d="M16 13.7 14.8 29h2.4L16 13.7ZM14.5 11 5.3 7.2 4 9.4l9.8 3.2M17.5 11l9.2-5.3 1.4 2.1-9.2 6.1"/>'
        "</svg></span>"
    )


def render_kpi_card(slot, title: str, value: str, kind: str) -> None:
    with slot.container():
        with st.container(border=True, key=f"kpi-{kind}"):
            st.markdown(f'<div class="kpi-label">{title}</div>', unsafe_allow_html=True)
            if kind == "availability":
                bars = "".join(
                    f'<span style="--bar-height:{height}%"></span>'
                    for height in EQUALIZER_HEIGHTS
                )
                content = (
                    f'<div class="kpi-content"><div class="kpi-value green">{value}'
                    f'<span class="availability-badge">{value}</span></div>'
                    f'<div class="equalizer">{bars}</div></div>'
                )
            elif kind == "capacity":
                try:
                    progress = min(100.0, max(0.0, float(value.rstrip("%"))))
                except ValueError:
                    progress = 0.0
                content = (
                    f'<div class="kpi-content"><div class="kpi-value cyan">{value}</div>'
                    f'<div class="capacity-track"><div class="capacity-fill" '
                    f'style="width:{progress}%"></div></div></div>'
                )
            else:
                content = (
                    f'<div class="kpi-content"><div class="kpi-value">{value}&nbsp;'
                    '<span class="kpi-unit">kWh</span></div></div>'
                )
            st.markdown(content, unsafe_allow_html=True)


def render_severity_bars(alerts: list[dict]) -> None:
    colors = {
        "Critical": "#EF4444",
        "High": "#F97316",
        "Medium": "#FACC15",
    }
    counts = {
        severity: sum(alert["severity"] == severity for alert in alerts)
        for severity in colors
    }
    maximum = max(counts.values(), default=0)
    for severity, color in colors.items():
        width = 0 if maximum == 0 else round(counts[severity] / maximum * 100)
        st.markdown(
            f'<div class="severity-row"><span>{severity}</span>'
            f'<div class="severity-track"><div class="severity-fill" '
            f'style="width:{width}%;background:{color}"></div></div>'
            f'<span class="severity-count">{counts[severity]}</span></div>',
            unsafe_allow_html=True,
        )


def render_alert_table(alerts: list[dict]) -> None:
    if not alerts:
        st.markdown(
            '<div class="empty-note">No active anomalies or turbine risks.</div>',
            unsafe_allow_html=True,
        )
        return
    rows = []
    for alert in sorted(alerts, key=lambda item: (-item["risk"], item["turbine_id"]))[:3]:
        age = alert["age_seconds"]
        rows.append(
            "<tr>"
            f'<td>{html.escape(DISPLAY_NAMES[alert["turbine_id"]])}</td>'
            f'<td>{html.escape(alert["issue"])}</td>'
            f'<td class="risk-score">{alert["risk"]:.0f}%</td>'
            f'<td>{html.escape(age_label(age))}</td>'
            "</tr>"
        )
    st.markdown(
        '<table class="alerts-table"><thead><tr><th>TURBINE</th><th>RULE</th>'
        '<th>RISK</th><th>AGE/ETA</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table>",
        unsafe_allow_html=True,
    )


def render_turbine_card(
    turbine_id: str,
    record: dict | None,
    daily_kwh: float,
    efficiency: float,
    spark_rows: list[dict],
) -> None:
    status = turbine_status(record)
    status_class = {
        "HEALTHY": "healthy",
        "WARNING": "warning",
        "OFFLINE": "offline",
    }[status["status"]]
    if record is None or record.get("power_state") == "unavailable":
        power_label = "— kW"
    else:
        active_power = record.get("active_power_kw")
        power_label = "— kW" if active_power is None else f"{active_power:,.1f} kW"
    wind_speed = None if record is None else record.get("wind_speed_ms")
    wind_label = "—" if wind_speed is None else f"{wind_speed:.1f} m/s"

    st.markdown(
        f'<div class="turbine-card-head"><div class="turbine-name">'
        f'{turbine_icon()}<span>{DISPLAY_NAMES[turbine_id]}</span></div>'
        f'<span class="status-badge {status_class}">{status["status"]}</span></div>'
        '<div class="metric-grid">'
        f'<div><div class="metric-label">Power kW</div>'
        f'<div class="metric-value power">{power_label}</div></div>'
        f'<div><div class="metric-label">Wind m/s</div>'
        f'<div class="metric-value wind">{wind_label}</div></div>'
        f'<div><div class="metric-label">Daily kWh</div>'
        f'<div class="metric-value">{daily_kwh:,.0f} kWh</div></div>'
        f'<div><div class="metric-label">Efficiency (kWh/m/s)</div>'
        f'<div class="metric-value">{efficiency:.1f}</div></div>'
        "</div>",
        unsafe_allow_html=True,
    )
    if spark_rows:
        st.plotly_chart(
            sparkline_figure(spark_rows),
            use_container_width=True,
            config={"displayModeBar": False},
            key=f"spark-{turbine_id}",
        )
    else:
        st.markdown(
            '<div class="empty-note">No sparkline data in this window.</div>',
            unsafe_allow_html=True,
        )


@st.fragment(run_every=refresh_interval)
def render_dashboard() -> None:
    try:
        collection = get_collection()
        collection.database.command("ping")
        lifetime_kwh = lifetime_energy_exported(collection)
        availability = fleet_availability(collection)
        capacity = capacity_factor_summary(collection, window_minutes)
        trend_rows = recent_telemetry(collection, "All", window_minutes)
        readings = latest_readings(collection)
        daily_kwh = daily_energy(collection)
        efficiencies = production_efficiency_summary(collection, window_minutes)
        anomalies = latest_anomalies(collection)
    except (PyMongoError, RuntimeError, ValueError) as exc:
        st.error(f"MongoDB analytics unavailable: {exc}")
        return

    availability_pct = float(availability.get("availability_pct", 0.0))
    capacity_pct = float(capacity["fleet_average"])
    render_kpi_card(
        metric_slots[0],
        "LIFETIME ENERGY EXPORTED",
        f"{lifetime_kwh:,.0f}",
        "energy",
    )
    render_kpi_card(
        metric_slots[1],
        "FLEET AVAILABILITY",
        f"{availability_pct:.0f}%",
        "availability",
    )
    render_kpi_card(
        metric_slots[2],
        "AVERAGE CAPACITY FACTOR",
        f"{capacity_pct:.0f}%",
        "capacity",
    )

    latest_by_turbine = {row["turbine_id"]: row for row in readings}
    anomalies_by_turbine = {row["turbine_id"]: row for row in anomalies}
    statuses = {
        turbine_id: turbine_status(latest_by_turbine.get(turbine_id))
        for turbine_id in TURBINES
    }
    healthy_count = sum(
        statuses[turbine_id]["status"] == "HEALTHY"
        for turbine_id in TURBINES
    )
    critical_count = sum(
        statuses[turbine_id]["status"] == "OFFLINE"
        for turbine_id in TURBINES
    )
    at_risk_count = len(TURBINES) - healthy_count - critical_count

    with dashboard_slot.container(key="dashboard-layout"):
        body = st.columns([3.5, 1], gap="small")
        with body[0]:
            st.markdown(
                '<div class="section-heading overview-heading"><span class="section-prefix">'
                'WIND SECTION · </span>WIND FARM OVERVIEW</div>',
                unsafe_allow_html=True,
            )
            overview = st.columns([2.67, 1.0], gap="small")
            with overview[0]:
                with st.container(border=True, key="trend-panel"):
                    st.markdown(
                        f'<div class="card-heading">LIVE POWER &amp; WIND TREND · '
                        f'{selected_window.upper()}</div>'
                        '<div class="trend-meta"><div class="trend-legend">'
                        '<span class="power"><i class="legend-mark"></i>Power kW</span>'
                        '<span class="wind"><i class="legend-mark"></i>Wind m/s</span>'
                        '</div><span class="trend-note">Time point cap, 1000 point cap</span></div>',
                        unsafe_allow_html=True,
                    )
                    if trend_rows:
                        st.plotly_chart(
                            trend_figure(trend_rows),
                            use_container_width=True,
                            config={"displayModeBar": False},
                            key="business-power-wind-trend",
                        )
                    else:
                        st.markdown(
                            '<div class="empty-note">No telemetry in this time window.</div>',
                            unsafe_allow_html=True,
                        )
            with overview[1]:
                with st.container(border=True, key="fleet-health-panel"):
                    st.markdown('<div class="card-heading">FLEET HEALTH</div>', unsafe_allow_html=True)
                    health = st.columns([1.12, .88], vertical_alignment="center")
                    with health[0]:
                        st.plotly_chart(
                            fleet_health_figure(
                                healthy_count,
                                at_risk_count,
                                critical_count,
                            ),
                            use_container_width=True,
                            config={"displayModeBar": False},
                            key="fleet-health-donut",
                        )
                    with health[1]:
                        st.markdown(
                            '<div class="health-legend">'
                            f'<div class="health-legend-row"><i class="health-dot" '
                            f'style="background:#34D399"></i>{healthy_count}/{len(TURBINES)} Healthy</div>'
                            f'<div class="health-legend-row"><i class="health-dot" '
                            f'style="background:#FBBF24"></i>{at_risk_count} At-Risk</div>'
                            f'<div class="health-legend-row"><i class="health-dot" '
                            f'style="background:#EF4444"></i>{critical_count} Critical</div>'
                            '<div class="capacity-summary"><div class="kpi-label">'
                            'FLEET CAPACITY FACTOR</div>'
                            f'<strong>{capacity_pct:.0f}%</strong></div></div>',
                            unsafe_allow_html=True,
                        )

            st.markdown(
                '<div class="section-heading station-heading"><span class="section-prefix">STATION · </span>'
                'TURBINE PERFORMANCE</div>',
                unsafe_allow_html=True,
            )
            turbine_cards = st.columns(3, gap="small")
            for column, turbine_id in zip(turbine_cards, TURBINES):
                with column:
                    with st.container(
                        border=True,
                        key="turbine-" + turbine_id.lower(),
                    ):
                        spark_rows = [
                            row
                            for row in trend_rows
                            if row["turbine_id"] == turbine_id
                        ]
                        render_turbine_card(
                            turbine_id,
                            latest_by_turbine.get(turbine_id),
                            daily_kwh.get(turbine_id, 0.0),
                            efficiencies.get(turbine_id, 0.0),
                            spark_rows,
                        )

        with body[1]:
            st.markdown(
                '<div class="section-heading sidebar-heading"><span class="section-prefix">'
                'SIDEBAR · </span>ANOMALIES &amp; RISKS</div>',
                unsafe_allow_html=True,
            )
            alerts = []
            for turbine_id in TURBINES:
                if selected_turbine != "All" and turbine_id != selected_turbine:
                    continue
                latest = latest_by_turbine.get(turbine_id)
                current = statuses[turbine_id]
                anomaly = anomalies_by_turbine.get(turbine_id)
                if current["status"] == "HEALTHY" and anomaly is None:
                    continue
                source = anomaly or latest or {}
                alerts.append(
                    {
                        "turbine_id": turbine_id,
                        "status": current["status"],
                        "severity": (
                            "Critical"
                            if current["status"] == "OFFLINE"
                            else anomaly.get("severity", current["severity"])
                            if anomaly is not None
                            else current["severity"]
                        ),
                        "issue": (
                            current["issue"]
                            if current["status"] == "OFFLINE"
                            else source.get("anomaly_type")
                            or current["issue"]
                            or "Not generating"
                        ),
                        "risk": (
                            100.0
                            if current["status"] == "OFFLINE"
                            else float(source.get("risk_score") or current["risk"])
                        ),
                        "age_seconds": (
                            source.get("age_seconds")
                            if anomaly is not None and current["status"] != "OFFLINE"
                            else current["age_seconds"]
                        ),
                    }
                )

            with st.container(border=True, key="severity-panel"):
                st.markdown(
                    '<div class="card-heading">ACTIVE ANOMALIES · SEVERITY</div>',
                    unsafe_allow_html=True,
                )
                render_severity_bars(alerts)
                st.markdown(
                    f'<div class="alert-footer">{len(alerts)} active alert(s) '
                    'in selected scope.</div>',
                    unsafe_allow_html=True,
                )
            with st.container(border=True, key="risk-table-panel"):
                st.markdown(
                    '<div class="card-heading">AT-RISK TURBINES · TOP 3</div>',
                    unsafe_allow_html=True,
                )
                render_alert_table(alerts)


render_dashboard()
