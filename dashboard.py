"""The dashboard. It only reads saved results; it never checks a site itself.

Run:  .venv/bin/streamlit run dashboard.py
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone

import altair as alt
import pandas as pd
import streamlit as st

from monitor import history, storage
from monitor.alerts import KIND_NAMES
from monitor.config import ConfigError, load_config
from monitor.sample_data import SAMPLE_DB_PATH
from monitor.vitals import rate, responsiveness

LIVE, SAMPLE = "My sites", "Sample data"
# Name: (length, minutes per point on the uptime charts)
PERIODS = {
    "Last 24 hours": (timedelta(hours=24), 5),
    "Last 7 days": (timedelta(days=7), 60),
    "Last 30 days": (timedelta(days=30), 180),
}
LAB, FIELD = "Lab test", "Real users (28 days)"
STATUS_NAMES = {"up": "Up", "down": "Down", "unknown": "Unknown (our internet was down)"}
BADGES = {"Good": ":green-badge[✓ Good]", "Needs improvement": ":orange-badge[! Needs improvement]",
          "Poor": ":red-badge[✕ Poor]"}

# These colours were checked for colour-blind readers, on both backgrounds.
COLOURS = {
    "light": {"lab": "#257de0", "field": "#f47230", "text": "#666666", "grid": "#e7e7e7",
              "surface": "#ffffff", "up": "#0aac23", "down": "#dc3c3d", "unknown": "#9c9c9c"},
    "dark": {"lab": "#338ced", "field": "#e76624", "text": "#9c9c9c", "grid": "#303030",
             "surface": "#191919", "up": "#0aac23", "down": "#dc3c3d", "unknown": "#666666"},
}


def show_value(metric: str, value) -> str:
    if value is None or pd.isna(value):
        return "No data"
    return f"{value:.2f}" if metric == "cls" else f"{value:,.0f} ms"


def styled(chart, colours: dict, height: int):
    return (chart.properties(height=height)
            .configure_view(strokeWidth=0)
            .configure_axis(gridColor=colours["grid"], domainColor=colours["grid"],
                            tickColor=colours["grid"], labelColor=colours["text"],
                            titleColor=colours["text"], labelFontSize=12, titleFontWeight="normal")
            .configure_legend(labelColor=colours["text"], labelFontSize=12, labelLimit=300,
                              symbolOpacity=1))


def time_axis(start, end):
    return alt.X("checked_at:T", title=None, scale=alt.Scale(domain=[start, end]),
                 axis=alt.Axis(grid=False, labelOverlap=True, tickCount=7))


# --- uptime ------------------------------------------------------------------

def status_chart(slots: pd.DataFrame, start, end, colours: dict):
    data = slots.dropna(subset=["status"]).assign(
        name=lambda d: d["status"].map(STATUS_NAMES))
    names = list(STATUS_NAMES.values())
    chart = alt.Chart(data).mark_rect().encode(
        x=alt.X("start:T", title=None, scale=alt.Scale(domain=[start, end]),
                axis=alt.Axis(grid=False, labelOverlap=True, tickCount=7)),
        x2="end:T",
        color=alt.Color("name:N", title=None, legend=alt.Legend(orient="top"),
                        scale=alt.Scale(domain=names,
                                        range=[colours[s] for s in STATUS_NAMES])),
        tooltip=[alt.Tooltip("start:T", title="From", format="%d %b, %H:%M"),
                 alt.Tooltip("end:T", title="To", format="%d %b, %H:%M"),
                 alt.Tooltip("name:N", title="Worst status")])
    return styled(chart, colours, 100)  # includes the legend and the time axis


def response_chart(slots: pd.DataFrame, start, end, colours: dict):
    data = slots.rename(columns={"start": "checked_at"})
    base = alt.Chart(data).encode(x=time_axis(start, end))
    line = base.mark_line(strokeWidth=2, color=colours["lab"], strokeJoin="round").encode(
        y=alt.Y("response_ms:Q", title="Milliseconds", axis=alt.Axis(tickCount=5)))
    return styled(line + hover(base, "response_ms", "Response (ms)", ",.0f", colours,
                               colours["lab"]), colours, 220)


def hover(base, field: str, title: str, number_format: str, colours: dict, colour=None,
          extra=()):
    """A vertical line and a dot that follow the mouse."""
    nearest = alt.selection_point(nearest=True, on="pointerover", encodings=["x"], empty=False,
                                  clear="pointerout")
    seen = base.transform_filter(f"isValid(datum.{field})")
    tooltip = [alt.Tooltip("checked_at:T", title="Time", format="%d %b, %H:%M"), *extra,
               alt.Tooltip(f"{field}:Q", title=title, format=number_format)]
    rule = seen.mark_rule(color=colours["text"], strokeWidth=1).encode(
        opacity=alt.condition(nearest, alt.value(0.6), alt.value(0)),
        tooltip=tooltip).add_params(nearest)
    dot = seen.mark_point(size=70, filled=True, stroke=colours["surface"], strokeWidth=2,
                          **({"color": colour} if colour else {})).encode(
        y=f"{field}:Q", tooltip=tooltip,
        opacity=alt.condition(nearest, alt.value(1), alt.value(0)))
    return rule + dot


def show_uptime(conn, site: str, start: datetime, end: datetime, minutes: int, colours: dict):
    checks = history.uptime(conn, site, start)
    st.header("Uptime")
    if checks.empty:
        st.info("No uptime checks in this period.")
        return
    last = checks.iloc[-1]
    percent = history.uptime_percent(checks)
    typical = checks.loc[checks["status"] == "up", "response_ms"].median()
    tiles = st.columns(4)
    tiles[0].metric("Latest check", {"up": "✓ Up", "down": "✕ Down",
                                     "unknown": "? Unknown"}[last["status"]])
    tiles[0].caption(f"{last['checked_at']:%d %b, %H:%M}"
                     + (f" · {last['error']}" if pd.notna(last["error"]) else ""))
    # Rounding down, so 99.996% never shows as a perfect 100%.
    tiles[1].metric("Uptime", "No data" if percent is None else f"{int(percent * 100) / 100:.2f}%")
    tiles[2].metric("Typical response", show_value("response_ms", typical))
    tiles[3].metric("Failed checks", f"{(checks['status'] == 'down').sum():,}")

    slots = history.in_buckets(checks, minutes)
    left, right = local(start), local(end)
    each = {5: "5 minutes", 60: "hour", 180: "3 hours"}[minutes]
    st.subheader("Status")
    st.caption(f"The worst status in every {each}. Empty space means no checks ran.")
    st.altair_chart(status_chart(slots, left, right, colours), width="stretch", theme=None)
    st.subheader("Response time")
    st.caption(f"Median of successful checks in every {each}. Lower is better.")
    st.altair_chart(response_chart(slots, left, right, colours), width="stretch", theme=None)
    with st.expander("Show uptime checks as a table"):
        st.dataframe(checks.iloc[::-1], hide_index=True, width="stretch")


# --- vitals ------------------------------------------------------------------

def vital_chart(data: pd.DataFrame, metric: str, series: dict, limits, start, end,
                colours: dict):
    """One vital over time. series maps a column to its name on the chart."""
    long = data.melt("checked_at", list(series), "column", "value")
    long["name"] = long["column"].map(series)
    # Without this, a series with no data at all would still be in the legend.
    long = long[long.groupby("name")["value"].transform("count") > 0]
    names = [n for n in series.values() if n in set(long["name"])]
    palette = {LAB: colours["lab"], FIELD: colours["field"]}
    number_format = ".3f" if metric == "cls" else ",.0f"

    top = max(long["value"].max(), limits.good) * 1.15
    lines = pd.DataFrame([{"limit": v, "label": f"{n}: up to {show_value(metric, v)}"}
                          for n, v in (("Good", limits.good),
                                       ("Needs improvement", limits.poor)) if v <= top])
    limit_rule = alt.Chart(lines).mark_rule(strokeDash=[6, 4], strokeWidth=1.5,
                                            color=colours["text"]).encode(y="limit:Q")
    limit_text = alt.Chart(lines).mark_text(align="left", baseline="bottom", dx=4, dy=-3,
                                            fontSize=11, color=colours["text"]).encode(
        x=alt.value(0), y="limit:Q", text="label:N")

    base = alt.Chart(long).encode(
        x=time_axis(start, end),
        color=alt.Color("name:N", title=None, scale=alt.Scale(
            domain=names, range=[palette[n] for n in names]),
            legend=alt.Legend(orient="top") if len(names) > 1 else None))
    few = len(data) <= 12  # a line needs two points, so also draw dots when there are few
    line = base.mark_line(strokeWidth=2, strokeJoin="round",
                          point=alt.OverlayMarkDef(size=60, filled=True) if few else False).encode(
        y=alt.Y("value:Q", title=None if metric == "cls" else "Milliseconds",
                scale=alt.Scale(domain=[0, top], nice=False), axis=alt.Axis(tickCount=5)))
    marks = hover(base, "value", "Value", number_format, colours,
                  extra=[alt.Tooltip("name:N", title="Source")])
    return styled(limit_rule + limit_text + line + marks, colours, 230)


def latest_values(result, ratings: dict) -> str:
    """The newest check as a small table, lab and real users side by side."""
    def cell(metric, value):
        if value is None:
            return "No data"
        return f"{show_value(metric, value)} {BADGES[rate(value, ratings[metric])]}"

    metric, label, value = responsiveness(result)
    lab_cell = cell(metric, value) if metric == "tbt_ms" else "Not possible in a lab"
    field_cell = cell(metric, value) if metric == "inp_ms" else "INP unavailable"
    return "\n".join([
        f"| | {LAB} | {FIELD} |", "|---|---|---|",
        f"| **LCP**: main content appears | {cell('lcp_ms', result.lab_lcp_ms)} "
        f"| {cell('lcp_ms', result.field_lcp_ms)} |",
        f"| **CLS**: page jumps around | {cell('cls', result.lab_cls)} "
        f"| {cell('cls', result.field_cls)} |",
        f"| **{label}**: reaction to clicks | {lab_cell} | {field_cell} |"])


def show_vitals(conn, site: str, settings, start: datetime, end: datetime, colours: dict):
    st.header("Core Web Vitals")
    data = history.vitals(conn, site, settings.strategy, start)
    recent = storage.recent_vitals(conn, site, settings.strategy, 20)
    if not recent:
        st.info("No Core Web Vitals checks for this site.")
        return
    if recent[0].error:
        st.warning(f"The latest check had a problem: {recent[0].error}")
    good = next((r for r in recent if r.lab_lcp_ms is not None or r.field_scope), None)
    if good:
        when = local(good.checked_at)
        scope = {"page": "Real-user values are for this exact page.",
                 "origin": "Real-user values are for the whole website.",
                 None: "Google has no real-user data for this site."}[good.field_scope]
        st.caption(f"Checked {when:%d %b, %H:%M} on {settings.strategy}. {scope}")
        st.markdown(latest_values(good, settings.ratings))
    st.caption("**Lab test**: one simulated visit, so it reacts at once but varies a little. "
               "**Real users**: 75% of visits in the last 28 days were this good or better, "
               "so it reacts slowly.")
    if data.empty:
        st.info("No Core Web Vitals checks in this period.")
        return

    chart_data = history.break_at_gaps(data, timedelta(hours=13))  # over two missed checks
    has_inp = data["field_inp_ms"].notna().any()
    panels = [
        ("LCP: main content appears", "lcp_ms",
         {"lab_lcp_ms": LAB, "field_lcp_ms": FIELD}),
        ("CLS: page jumps around", "cls", {"lab_cls": LAB, "field_cls": FIELD}),
        ("INP: reaction to clicks (real users)", "inp_ms", {"field_inp_ms": FIELD}),
        ("TBT (lab metric)" + ("" if has_inp else ", as INP is unavailable"),
         "tbt_ms", {"lab_tbt_ms": LAB}),
    ]
    if not has_inp:
        panels.pop(2)
    for number, (title, metric, series) in enumerate(panels):
        if number % 2 == 0:
            columns = st.columns(2)  # a new row, so neighbours line up
        with columns[number % 2]:
            st.subheader(title)
            if data[list(series)].notna().any().any():
                st.altair_chart(
                    vital_chart(chart_data, metric, series, settings.ratings[metric],
                                local(start), local(end), colours),
                    width="stretch", theme=None)
            else:
                st.info("No data in this period.")
    with st.expander("Show Core Web Vitals checks as a table"):
        st.dataframe(data.iloc[::-1], hide_index=True, width="stretch")


# --- the page ----------------------------------------------------------------

def local(moment: datetime) -> pd.Timestamp:
    return pd.Timestamp(moment.astimezone().replace(tzinfo=None))


def show_problems(conn, site: str):
    problems = history.problems(conn, site)
    for problem in problems[problems["closed_at"].isna()].itertuples():
        # Escaped, because the text holds a URL and is not meant as formatting.
        details = problem.details.replace("$", "\\$").replace("[", "\\[")
        st.error(f"**{KIND_NAMES.get(problem.kind, problem.kind)}** since "
                 f"{problem.opened_at:%d %b, %H:%M}. {details}", icon="🚨")
    return problems


def show_problem_history(problems: pd.DataFrame):
    st.header("Problem history")
    if problems.empty:
        st.info("No problems recorded.")
        return
    st.dataframe(
        problems.assign(kind=problems["kind"].map(lambda k: KIND_NAMES.get(k, k))),
        hide_index=True, width="stretch",
        column_config={"kind": "Problem", "details": st.column_config.TextColumn(
                           "Details", width="large"),
                       "opened_at": "Started", "closed_at": "Ended", "notified_at": "Emailed"})


def has_data(path) -> bool:
    if not path.exists():
        return False
    with closing(storage.connect(path)) as conn:
        return bool(history.sites(conn))


def main():
    st.set_page_config(page_title="Uptime monitor", page_icon="📈", layout="wide")
    st.title("Website uptime and Core Web Vitals")
    try:
        settings = load_config().vitals
    except ConfigError as error:
        st.error(f"Problem in config: {error}")
        return

    live_ready, sample_ready = has_data(storage.DB_PATH), has_data(SAMPLE_DB_PATH)
    filters = st.columns(3)
    source = filters[0].selectbox("Data", [LIVE, SAMPLE],
                                  index=1 if sample_ready and not live_ready else 0)
    if not (live_ready if source == LIVE else sample_ready):
        command = "monitor.uptime" if source == LIVE else "monitor.sample_data"
        st.info(f"Nothing here yet. Run this first: `.venv/bin/python -m {command}`")
        return
    if source == SAMPLE:
        st.info("These are made-up results, not real websites.")

    with closing(storage.connect(storage.DB_PATH if source == LIVE else SAMPLE_DB_PATH)) as conn:
        site = filters[1].selectbox("Site", history.sites(conn))
        period = filters[2].selectbox("Period", list(PERIODS), index=1)
        length, minutes = PERIODS[period]
        # Sample data does not grow, so its periods end at its own last check.
        end = datetime.now(timezone.utc) if source == LIVE else history.latest_check(conn)
        start = end - length
        colours = COLOURS["dark" if st.context.theme.type == "dark" else "light"]

        problems = show_problems(conn, site)
        show_uptime(conn, site, start, end, minutes, colours)
        show_vitals(conn, site, settings, start, end, colours)
        show_problem_history(problems)


main()
