"""Design tokens and chart styling shared by every page.

Pure Python (no Streamlit import) so it can be tested. Page colours, fonts and the categorical
chart palette live in .streamlit/config.toml; this module holds what config cannot express:
mode-aware gain/loss and status colours, chart layout conventions, and figure builders
(risk gauge) used on several pages.

Categorical palette: the validated 8-hue default from the dataviz method (fixed order, one set of
steps per mode). Gain/loss are never colour-only: values always carry a +/- sign or an arrow.
"""
from __future__ import annotations

import plotly.graph_objects as go

FONT = "Inter, -apple-system, Segoe UI, sans-serif"

MODES = {
    "light": {
        "text": "#0F172A", "muted": "#64748B", "faint": "#94A3B8", "grid": "#EEF2F6",
        "border": "#E2E8F0", "surface": "#FFFFFF", "surface2": "#F8FAFC", "bg": "#F5F7FA",
        "gain": "#047857", "loss": "#B91C1C", "neutral": "#94A3B8", "accent": "#0369A1", "ai": "#6D28D9",
        "good": "#047857", "warning": "#B45309", "critical": "#B91C1C",
        "band_low": "#D1FAE5", "band_mid": "#FEF3C7", "band_high": "#FEE2E2",
        "categorical": ["#0369A1", "#EA7317", "#0F9D7A", "#C99A06", "#DB4F8E", "#4D7C0F", "#6D5BD0", "#DC4C4C"],
    },
    "dark": {
        "text": "#F1F5F9", "muted": "#94A3B8", "faint": "#64748B", "grid": "#1A2638",
        "border": "#263449", "surface": "#111C2E", "surface2": "#172337", "bg": "#0B1120",
        "gain": "#34D399", "loss": "#F87171", "neutral": "#64748B", "accent": "#38BDF8", "ai": "#A78BFA",
        "good": "#34D399", "warning": "#FBBF24", "critical": "#F87171",
        "band_low": "#123D33", "band_mid": "#3F3415", "band_high": "#4C2128",
        "categorical": ["#38BDF8", "#F59E5B", "#34D3A6", "#E7B93E", "#F07DB3", "#8BCB4B", "#A598F5", "#F87171"],
    },
}

RISK_BANDS = ((0, 25, "Low"), (25, 50, "Moderate"), (50, 100, "High"))   # same cut-offs as risk.assess


def tokens(mode: str | None) -> dict:
    return MODES["dark" if mode == "dark" else "light"]


def signed_color(value, mode: str | None) -> str:
    t = tokens(mode)
    if value is None or value != value or value == 0:   # None / NaN / zero
        return t["neutral"]
    return t["gain"] if value > 0 else t["loss"]


def style_chart(fig: go.Figure, mode: str | None, height: int | None = None, legend: bool | None = None,
                hovermode: str | None = None) -> go.Figure:
    """Common layout: transparent surfaces, recessive grid, compact margins, top legend, readable hover."""
    t = tokens(mode)
    fig.update_layout(
        font=dict(family=FONT, size=12, color=t["muted"]),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        hoverlabel=dict(bgcolor=t["surface"], bordercolor=t["border"], font=dict(family=FONT, size=12, color=t["text"])),
        legend_font_color=t["muted"],
    )
    # Only fill in what the chart did not set itself (charts with annotations need their own margins).
    if fig.layout.margin.t is None:
        fig.update_layout(margin=dict(l=0, r=8, t=8, b=0))
    if fig.layout.legend.orientation is None:
        fig.update_layout(legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None))
    if fig.layout.barcornerradius is None:
        fig.update_layout(barcornerradius=4)
    fig.update_xaxes(gridcolor=t["grid"], zerolinecolor=t["border"], linecolor=t["border"], tickfont=dict(color=t["muted"]))
    fig.update_yaxes(gridcolor=t["grid"], zerolinecolor=t["border"], linecolor=t["border"], tickfont=dict(color=t["muted"]))
    if height:
        fig.update_layout(height=height)
    if legend is not None:
        fig.update_layout(showlegend=legend)
    if hovermode:
        fig.update_layout(hovermode=hovermode)
    return fig


def range_buttons(labels: dict[str, str]) -> dict:
    """Plotly range-selector for time axes. `labels` maps '1M','3M','6M','1Y','ALL' to display text."""
    steps = [("1M", 1, "month"), ("3M", 3, "month"), ("6M", 6, "month"), ("1Y", 1, "year")]
    buttons = [dict(count=c, label=labels.get(k, k), step=s, stepmode="backward") for k, c, s in steps]
    buttons.append(dict(step="all", label=labels.get("ALL", "All")))
    return dict(buttons=buttons, x=0, y=1.12, font=dict(size=11))


def risk_level(score) -> str:
    """Same cut-offs as risk.assess: Low < 25 <= Moderate < 50 <= High."""
    if score is None:
        return "Unknown"
    return "Low" if score < 25 else "Moderate" if score < 50 else "High"


def risk_gauge(score, mode: str | None, title: str = "", height: int = 190) -> go.Figure:
    """0-100 gauge with the fixed Low / Moderate / High bands. `score=None` draws an empty gauge."""
    t = tokens(mode)
    level_color = {"Low": t["good"], "Moderate": t["warning"], "High": t["critical"]}.get(risk_level(score), t["faint"])
    fig = go.Figure(go.Indicator(
        mode="gauge+number", value=score if score is not None else 0,
        number=dict(suffix="/100", font=dict(family=FONT, size=30, color=t["text"]),
                    valueformat="d") if score is not None else dict(font=dict(size=1, color="rgba(0,0,0,0)")),
        title=dict(text=title, font=dict(family=FONT, size=12, color=t["muted"])) if title else None,
        gauge=dict(
            shape="angular", axis=dict(range=[0, 100], tickvals=[0, 25, 50, 100], tickwidth=1,
                                       tickcolor=t["border"], tickfont=dict(size=10, color=t["muted"])),
            bar=dict(color=level_color, thickness=0.28), bgcolor="rgba(0,0,0,0)", borderwidth=0,
            steps=[dict(range=[0, 25], color=t["band_low"]), dict(range=[25, 50], color=t["band_mid"]),
                   dict(range=[50, 100], color=t["band_high"])])))
    fig.update_layout(height=height, margin=dict(l=34, r=34, t=44 if title else 24, b=0),
                      paper_bgcolor="rgba(0,0,0,0)", font=dict(family=FONT))
    return fig


def risk_meter(score, mode: str | None, height: int = 46) -> go.Figure:
    """Compact horizontal 0-100 meter: the three fixed bands as a thin bar, a marker at the score.
    Replaces the large gauge where space matters (dashboard, risk page header)."""
    t = tokens(mode)
    fig = go.Figure()
    for lo, hi, level in RISK_BANDS:
        fig.add_shape(type="rect", x0=lo, x1=hi, y0=0.35, y1=0.65, line_width=0,
                      fillcolor=t["band_" + {"Low": "low", "Moderate": "mid", "High": "high"}[level]])
    if score is not None:
        c = {"Low": t["good"], "Moderate": t["warning"], "High": t["critical"]}[risk_level(score)]
        fig.add_shape(type="rect", x0=0, x1=max(min(score, 100), 0.8), y0=0.35, y1=0.65, line_width=0, fillcolor=c)
        fig.add_trace(go.Scatter(x=[score], y=[0.5], mode="markers", hoverinfo="skip", showlegend=False,
                                 marker=dict(size=13, color=t["surface"], line=dict(width=3, color=c))))
    fig.update_xaxes(range=[-2, 102], tickvals=[0, 25, 50, 100], showgrid=False, zeroline=False, fixedrange=True,
                     tickfont=dict(size=10, color=t["faint"]), ticks="")
    fig.update_yaxes(range=[0, 1], visible=False, fixedrange=True)
    fig.update_layout(height=height, margin=dict(l=4, r=4, t=0, b=0), paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", showlegend=False, font=dict(family=FONT))
    return fig


def split_ai_sections(text: str) -> tuple[list[tuple[str, str]], str]:
    """Split Claude Markdown into ([(heading, body), ...], footer). Headings are '### ' lines;
    text before the first heading becomes a section with an empty heading. The disclaimer
    line (and anything after it) is returned as the footer so the UI can show it separately."""
    from nepse.ai import DISCLAIMER
    body, footer = text or "", ""
    i = body.rfind(DISCLAIMER)
    if i != -1:
        body, footer = body[:i].rstrip().rstrip("*").rstrip(), DISCLAIMER
    sections: list[tuple[str, str]] = []
    head, buf = "", []
    for line in body.splitlines():
        if line.startswith("### ") or line.startswith("## "):
            if head or "".join(buf).strip():
                sections.append((head, "\n".join(buf).strip()))
            head, buf = line.lstrip("#").strip(), []
        else:
            buf.append(line)
    if head or "".join(buf).strip():
        sections.append((head, "\n".join(buf).strip()))
    return sections, footer
