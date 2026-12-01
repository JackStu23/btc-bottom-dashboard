import json
import math
import os
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from extended_series import CVDD, cvdd_observation, read_extended
from market_series import daily_window, metric_signal, read_price_chart, read_series

DATA_PATH = Path("data.json")
SIGNALS = {
    100: ("Triggered", "green"),
    50: ("Near Trigger", "ochre"),
    0: ("Threshold Not Met", "red"),
}


def fetch_bytes(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def fetch_json(url: str):
    return json.loads(fetch_bytes(url).decode("utf-8"))


def download_report(url, name):
    try:
        return fetch_bytes(url)
    except OSError as error:
        print(f"{name}: {error}")
        return b""


def fetch_source(url, name, expected_type=dict):
    try:
        payload = fetch_json(url)
        if not isinstance(payload, expected_type):
            raise ValueError(f"expected JSON {expected_type.__name__}")
        return payload
    except (OSError, ValueError) as error:
        print(f"{name}: {error}")
        return expected_type()


def usd_value(values):
    try:
        value = float(values["usd"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def coingecko_timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc) if stamp.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def track_value(record, key, freshness, value, as_of):
    date = as_of.isoformat(timespec="seconds") if as_of is not None else None
    previous = freshness.get("as_of")
    if value is not None and date is not None and (previous is None or date >= previous):
        record[key] = value
        freshness.update(as_of=date, status="current")
        return True

    if record.get(key) not in (None, "", "Data Unavailable"):
        freshness.update(as_of=previous, status="stale")
    else:
        record[key] = "Data Unavailable"
        freshness.update(as_of=None, status="unavailable")
    return False


def fear_greed_history(readings, latest):
    daily = {}
    for reading in readings:
        try:
            stamp = datetime.fromtimestamp(int(reading["timestamp"]), timezone.utc)
            value = int(reading["value"])
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue
        if 0 <= value <= 100:
            daily[stamp.date()] = value

    dates = [latest.date() - timedelta(days=offset) for offset in range(30, -1, -1)]
    if all(date in daily for date in dates):
        return {
            "as_of": latest.isoformat(timespec="seconds"),
            "values": [daily[date] for date in dates],
        }
    print("Alternative.me: incomplete 30-day history")
    return None


def apply_daily_metric(metric, values, source, today):
    latest = max((day for day in values if day <= today), default=None)
    freshness = metric.setdefault("freshness", {})
    if latest is None or (today - latest).days > 3:
        track_value(metric, "value", freshness, None, None)
        return None

    value = values[latest]
    dates = daily_window(latest, 31)
    has_history = all(day in values for day in dates)
    change = (value / values[dates[0]] - 1) * 100 if has_history and values[dates[0]] > 0 else None
    label, points = metric_signal(metric["name"], value, change)
    as_of = datetime.combine(latest, datetime.min.time(), timezone.utc)
    if not track_value(metric, "value", freshness, label, as_of):
        return None

    metric["source"] = source
    if has_history:
        metric["trend_series"] = {"as_of": freshness["as_of"], "values": [values[day] for day in dates]}
    if points is None:
        metric.update(status="Data Unavailable", color="grey")
    else:
        status, color = SIGNALS[points]
        metric.update(status=status, color=color)
    return points


def apply_extended_metric(metric, reading, today):
    freshness = metric.setdefault("freshness", {})
    allowed_age = {"U.S. Spot Bitcoin ETF Flows": 5, "Rates, Inflation & Risk Assets": 7}
    max_age = allowed_age.get(metric["name"], 3)
    if reading is None or not 0 <= (today - reading[0]).days <= max_age:
        track_value(metric, "value", freshness, None, None)
        return None

    day, label, points, source, dates, values, period = reading
    stamp = datetime.combine(day, datetime.min.time(), timezone.utc)
    if not track_value(metric, "value", freshness, label, stamp):
        return None

    metric["source"] = source
    if len(values) >= 2:
        metric["trend_series"] = {
            "as_of": freshness["as_of"],
            "values": values,
            "positions": [1 - (day - date).days / 30 for date in dates],
            "period": period,
        }
    status = SIGNALS.get(points, ("Not Scored", "grey"))
    if metric["name"] == "Futures Open Interest" and points == 50:
        status = ("Partial Reset", "ochre")
    metric["status"], metric["color"] = status
    return points


def score_range(metrics, buckets, points, now):
    breakdown = {}
    missing = []
    for index in range(1, len(buckets) + 1):
        key = f"b{index}"
        names = [metric["name"] for metric in metrics if metric["bucket"] == index]
        available = [points[name] for name in names if name in points]
        absent = [name for name in names if name not in points]
        missing.extend(absent)
        breakdown[key] = {
            "lower": sum(available) / len(names),
            "upper": (sum(available) + 100 * len(absent)) / len(names),
        }

    def weighted_range(keys):
        total_weight = sum(buckets[key]["weight"] for key in keys)
        return {
            bound: round(sum(breakdown[key][bound] * buckets[key]["weight"] for key in keys) / total_weight, 2)
            for bound in ("lower", "upper")
        }

    keys = list(breakdown)
    return {
        "as_of": now.isoformat(timespec="seconds"),
        **weighted_range(keys),
        "internal": weighted_range(keys[:3]),
        "external": weighted_range(keys[3:]),
        "buckets": {
            key: {bound: round(value, 2) for bound, value in bounds.items()}
            for key, bounds in breakdown.items()
        },
        "covered": len(metrics) - len(missing),
        "total": len(metrics),
        "missing": missing,
    }


def refresh_due(previous, now):
    stamp = coingecko_timestamp(previous)
    if stamp is None:
        return True
    def slot(instant):
        return (int(instant.timestamp()) - 23 * 60) // (2 * 60 * 60)
    return slot(stamp) < slot(now)


def refresh_floors(floors, realized_prices, cvdd, today):
    last_day = max(realized_prices, default=None)
    structural = (last_day, realized_prices[last_day]) if last_day is not None else None
    freshness = floors.setdefault("freshness", {})
    for key, observation, source, rationale, max_age in (
        ("structural", structural, "Coin Metrics · PriceUSD ÷ MVRV",
         "Coin Metrics daily BTC PriceUSD divided by MVRV for the same UTC day.", 3),
        ("tail_risk", cvdd, "Adler Insights · CVDD",
         "Published Adler Insights CVDD model reference for the dated UTC observation.", 3),
    ):
        status = freshness.setdefault(key, {})
        if not status.get("as_of"):
            legacy = {"structural": "(26 Nov 2026)", "tail_risk": "(27 Nov 2026)"}[key]
            if legacy in floors.get(key + "_basis", ""):
                observed = datetime.strptime(legacy, "(%d %b %Y)").replace(tzinfo=timezone.utc)
                status["as_of"] = observed.isoformat(timespec="seconds")
        if observation is None or not 0 <= (today - observation[0]).days <= max_age:
            track_value(floors, key, status, None, None)
            continue
        day, value = observation
        when = datetime.combine(day, datetime.min.time(), timezone.utc)
        if track_value(floors, key, status, f"${value:,.0f}", when):
            floors[key + "_value_usd"] = round(value)
            floors[key + "_basis"] = source
            floors[key + "_rationale"] = f"{rationale} Observation: {day.isoformat()}."


def get_phase(score: float) -> str:
    if score >= 80:
        return "Confirmed Generational Bottom / Accumulation"
    if score >= 60:
        return "Late-Stage Bear Market — Transitioning to Recovery"
    if score >= 45:
        return "Late-Stage Bear Market — Value Without Liquidity"
    if score >= 25:
        return "Mid-Stage Bear / Distribution"
    return "Euphoria / Cycle Top Risk"


def main():
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    now_utc = datetime.now(timezone.utc)
    previous = data["scores"].get("live_range", {}).get("as_of")
    timed_refresh = (os.getenv("GITHUB_EVENT_NAME") == "schedule"
                     or os.getenv("BTC_SCHEDULED_RETRY") == "true")
    if timed_refresh and not refresh_due(previous, now_utc):
        print("This two-hour publication window already has a dashboard update.")
        return
    date_str = now_utc.strftime("%-d %B %Y")
    time_str = now_utc.strftime("%H:%M UTC")

    meta = data["meta"]
    freshness = meta.setdefault("freshness", {})
    market = fetch_source(
        "https://api.coingecko.com/api/v3/coins/bitcoin?localization=false&tickers=false&market_data=true&community_data=false&developer_data=false",
        "CoinGecko",
    )
    market_data = market.get("market_data") or {}
    if not isinstance(market_data, dict):
        market_data = {}
    market_as_of = coingecko_timestamp(
        market_data.get("last_updated") or market.get("last_updated")
    )
    for key, source_key, pattern in (
        ("spot_price", "current_price", "${:,.2f}"),
        ("monthly_change", "price_change_percentage_30d_in_currency", "{:+.2f}%"),
    ):
        value = usd_value(market_data.get(source_key))
        formatted = pattern.format(value) if value is not None else None
        track_value(meta, key, freshness.setdefault(key, {}), formatted, market_as_of)

    fng = fetch_source("https://api.alternative.me/fng/?limit=31", "Alternative.me")
    readings = fng.get("data") or []
    reading = readings[0] if isinstance(readings, list) and readings else {}
    if not isinstance(reading, dict):
        reading = {}
    try:
        latest_fng = int(reading["value"])
        fng_as_of = datetime.fromtimestamp(int(reading["timestamp"]), timezone.utc)
        if not 0 <= latest_fng <= 100:
            raise ValueError("index outside 0–100")
        if not 0 <= (now_utc.date() - fng_as_of.date()).days <= 3:
            raise ValueError("index observation outside current data window")
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as error:
        print(f"Alternative.me: no usable dated reading ({error})")
        latest_fng = None
        fng_as_of = None

    points = {}
    for metric in data["metrics"]:
        if metric["name"] == "Crypto Fear & Greed Index":
            applied = track_value(
                metric, "value", metric.setdefault("freshness", {}),
                str(latest_fng) if latest_fng is not None else None, fng_as_of,
            )
            if applied:
                metric["source"] = "Alternative.me"
                fear_points = 100 if latest_fng <= 20 else 50 if latest_fng <= 25 else 0
                points[metric["name"]] = fear_points
                status, color = SIGNALS[fear_points]
                metric.update(status=status, color=color)
                history = fear_greed_history(readings, fng_as_of)
                if history is not None:
                    metric["trend_series"] = history

    daily_series, close, realized_prices, daily_ohlc = read_series(now_utc.date(), fetch_source)
    cvdd = cvdd_observation(download_report(CVDD, "Adler Insights CVDD"))
    refresh_floors(data["floors"], realized_prices, cvdd, now_utc.date())
    extended = read_extended(
        now_utc.date(), download_report, close, data["metrics"], data.setdefault("macro_context", {}),
    )
    for metric in data["metrics"]:
        name = metric["name"]
        if name in daily_series:
            values, source = daily_series[name]
            result = apply_daily_metric(metric, values, source, now_utc.date())
        elif name in extended:
            result = apply_extended_metric(metric, extended[name], now_utc.date())
        else:
            continue
        if result is not None:
            points[name] = result

    data["price_chart"] = read_price_chart(data.get("price_chart", {}), daily_ohlc, now_utc, fetch_source)

    data["meta"]["date"] = date_str
    data["meta"]["time_utc"] = time_str

    b = data["scores"]["buckets"]
    scores = data["scores"]
    previous = scores.get("live_range", {})
    live = score_range(data["metrics"], b, points, now_utc)
    if live["covered"] == live["total"]:
        live["phase_label"] = get_phase(live["lower"])
        comparable = previous.get("covered") == live["total"] and previous.get("phase_label")
        live["delta_vs_prior"] = round(live["lower"] - previous["lower"], 2) if comparable else None
    scores["live_range"] = live
    for k in ("b1", "b2", "b3", "b4", "b5"):
        b[k]["weighted"] = round(float(b[k]["score"]) * float(b[k]["weight"]), 2)

    internal_raw = (
        b["b1"]["weighted"] + b["b2"]["weighted"] + b["b3"]["weighted"]
    ) / 0.60
    external_raw = (b["b4"]["weighted"] + b["b5"]["weighted"]) / 0.40
    composite_raw = (
        b["b1"]["weighted"]
        + b["b2"]["weighted"]
        + b["b3"]["weighted"]
        + b["b4"]["weighted"]
        + b["b5"]["weighted"]
    )

    data["scores"]["internal"] = round(internal_raw, 2)
    data["scores"]["external"] = round(external_raw, 2)
    data["scores"]["composite"] = round(composite_raw, 2)
    data["scores"]["phase_label"] = get_phase(data["scores"]["composite"])

    DATA_PATH.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
