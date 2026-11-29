import json
import math
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA_PATH = Path("data.json")


def fetch_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_source(url, name):
    try:
        payload = fetch_json(url)
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        return payload
    except (OSError, ValueError) as error:
        print(f"{name}: {error}")
        return {}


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
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as error:
        print(f"Alternative.me: no usable dated reading ({error})")
        latest_fng = None
        fng_as_of = None

    for metric in data["metrics"]:
        if metric["name"] == "Crypto Fear & Greed Index":
            applied = track_value(
                metric, "value", metric.setdefault("freshness", {}),
                str(latest_fng) if latest_fng is not None else None, fng_as_of,
            )
            if applied:
                metric["status"] = "Triggered" if latest_fng <= 20 else "Near Trigger"
                metric["color"] = "green" if latest_fng <= 20 else "ochre"
                history = fear_greed_history(readings, fng_as_of)
                if history is not None:
                    metric["trend_series"] = history

    data["meta"]["date"] = date_str
    data["meta"]["time_utc"] = time_str

    b = data["scores"]["buckets"]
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
