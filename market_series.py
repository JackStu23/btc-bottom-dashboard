"""Daily observations for the BTC bottom dashboard's public sources."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from statistics import mean

COIN_METRICS = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
KRAKEN = "https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval="
HASH_RATE = "https://api.blockchain.info/charts/hash-rate?timespan=100days&format=json&sampled=false"
STABLECOINS = "https://stablecoins.llama.fi/stablecoincharts/all"
CYCLE_HIGH = date(2025, 10, 6)


def utc_day(timestamp):
    return datetime.fromtimestamp(int(timestamp), timezone.utc).date()


def daily_values(rows, get_day, get_value):
    values = {}
    for row in rows or []:
        try:
            day, value = get_day(row), float(get_value(row))
        except (KeyError, TypeError, ValueError, IndexError, OSError, OverflowError):
            continue
        if isfinite(value):
            values[day] = value
    return values


def daily_window(latest, count):
    return [latest - timedelta(days=offset) for offset in range(count - 1, -1, -1)]


def rolling_ratio(values, numerator_days, denominator_days):
    result = {}
    for day in values:
        dates = daily_window(day, denominator_days)
        if all(d in values for d in dates):
            denominator = mean(values[d] for d in dates)
            if denominator > 0:
                result[day] = mean(values[d] for d in dates[-numerator_days:]) / denominator
    return result


def kraken_candles(fetch, minutes):
    response = fetch(f"{KRAKEN}{minutes}", f"Kraken BTC/USD ({minutes}m)")
    pairs = response.get("result")
    if response.get("error") or not isinstance(pairs, dict):
        return []
    return next((rows for key, rows in pairs.items() if key != "last" and isinstance(rows, list)), [])


def price_candles(rows, minutes, now):
    finished = {}
    for row in rows:
        try:
            end = int(row[0]) + minutes * 60
            opening, high, low, close = map(float, row[1:5])
        except (IndexError, TypeError, ValueError, OverflowError):
            continue
        prices = (opening, high, low, close)
        if (end <= now.timestamp() and all(isfinite(price) and price > 0 for price in prices)
                and low <= min(opening, close) <= max(opening, close) <= high):
            finished[end] = (end, *prices)
    return [finished[end] for end in sorted(finished)]


def read_price_chart(previous, daily_rows, now, fetch):
    # Kraken timestamps each bar at its start. The website keys each completed
    # candle by its end so the newest displayed UTC time is the observation cutoff.
    with ThreadPoolExecutor(max_workers=3) as pool:
        short, medium, weekly = pool.map(lambda minutes: kraken_candles(fetch, minutes), (15, 240, 10080))
    result = {}
    for key, rows, minutes, days in (
        ("15m", short, 15, 7), ("4h", medium, 240, 90), ("1d", daily_rows, 1440, 365),
        ("1w", weekly, 10080, 5 * 366 + 7),
    ):
        series = price_candles(rows, minutes, now)
        existing = previous.get(key) or {}
        saved = existing.get("candles", [])
        if len(series) < 2 or (saved and series[-1][0] < saved[-1][0]):
            if saved:
                result[key] = {**existing, "stale": True}
            continue
        earliest = series[-1][0] - days * 86400
        trimmed = [candle for candle in series if candle[0] >= earliest]
        if len(trimmed) >= 2:
            result[key] = {"candles": trimmed, "stale": False}
        elif saved:
            result[key] = {**existing, "stale": True}
    return result


def read_series(today, fetch):
    valuation = fetch(
        f"{COIN_METRICS}?assets=btc&metrics=CapMVRVCur,PriceUSD,HashRate&start_time={today - timedelta(days=100)}&page_size=150",
        "Coin Metrics valuation and hashrate",
    )
    mvrv_daily = daily_values(
        valuation.get("data", []), lambda row: date.fromisoformat(row["time"][:10]),
        lambda row: row["CapMVRVCur"],
    )
    mvrv_daily = {day: value for day, value in mvrv_daily.items() if value > 0}
    nupl_daily = {day: 1 - 1 / value for day, value in mvrv_daily.items()}
    issuance = fetch(
        f"{COIN_METRICS}?assets=btc&page_size=500&start_time={today - timedelta(days=410)}&metrics=IssTotUSD",
        "Coin Metrics issuance",
    )
    issuance_daily = daily_values(
        issuance.get("data", []), lambda row: date.fromisoformat(row["time"][:10]),
        lambda row: row["IssTotUSD"],
    )
    source_rows = valuation.get("data", [])
    hash_daily = daily_values(
        source_rows, lambda row: date.fromisoformat(row["time"][:10]), lambda row: row["HashRate"],
    )
    ratios = rolling_ratio({day: value for day, value in hash_daily.items() if day < today}, 30, 60)
    hash_source = "Coin Metrics HashRate · 30D / 60D SMA"
    if not ratios or (today - max(ratios)).days > 3:
        hash_rate = fetch(HASH_RATE, "Blockchain.com").get("values", [])
        fallback = daily_values(hash_rate, lambda row: utc_day(row["x"]), lambda row: row["y"])
        alternatives = rolling_ratio({day: value for day, value in fallback.items() if day < today}, 30, 60)
        if alternatives and (not ratios or max(alternatives) > max(ratios)):
            ratios, hash_source = alternatives, "Blockchain.com · 30D / 60D SMA"

    prices = daily_values(
        source_rows, lambda row: date.fromisoformat(row["time"][:10]), lambda row: row["PriceUSD"],
    )
    realized_prices = {
        day: price / mvrv_daily[day] for day, price in prices.items()
        if price > 0 and day in mvrv_daily and day < today
    }

    candles = kraken_candles(fetch, 1440)
    close = daily_values(candles, lambda row: utc_day(row[0]), lambda row: row[4])
    closed_days = {day: value for day, value in close.items() if day < today}

    stablecoins = fetch(STABLECOINS, "DefiLlama", list)
    stable_daily = daily_values(
        stablecoins, lambda row: utc_day(row["date"]),
        lambda row: row["totalCirculatingUSD"]["peggedUSD"],
    )
    netflow = fetch(
        f"{COIN_METRICS}?assets=btc&start_time={today - timedelta(days=45)}"
        "&page_size=100&metrics=FlowInExNtv,FlowOutExNtv",
        "Coin Metrics exchange flows",
    )
    net_daily = daily_values(
        netflow.get("data", []), lambda row: date.fromisoformat(row["time"][:10]),
        lambda row: float(row["FlowInExNtv"]) - float(row["FlowOutExNtv"]),
    )
    cycle = {day: (day - CYCLE_HIGH).days for day in daily_window(today, 31)}

    return {
        "MVRV Ratio": (mvrv_daily, "Coin Metrics MVRV (CapMVRVCur)"),
        "NUPL": (nupl_daily, "Derived from Coin Metrics MVRV (1 − 1 / MVRV)"),
        "Puell Multiple": (rolling_ratio(issuance_daily, 1, 365), "Coin Metrics issuance"),
        "Hash Ribbons": (ratios, hash_source),
        "Mayer Multiple": (rolling_ratio(closed_days, 1, 200), "Kraken BTC/USD"),
        "Cycle Clock": (cycle, "Cycle high on 2025-10-06"),
        "Total Stablecoin Market Cap": (stable_daily, "DefiLlama USD-pegged series"),
        "Exchange BTC Netflow": (net_daily, "Coin Metrics"),
    }, closed_days, realized_prices, candles


def metric_signal(name, value, change):
    if name == "MVRV Ratio":
        return f"{value:.3f}", 100 if value < 1 else 50 if value <= 1.20 else 0
    if name == "NUPL":
        return f"{value:.4f}", 100 if value < 0 else 50 if value <= 0.15 else 0
    if name == "Puell Multiple":
        return f"{value:.2f}×", 100 if value < 0.50 else 50 if value < 1 else 0
    if name == "Hash Ribbons":
        return f"{value:.3f}×", 100 if value < 1 else 0
    if name == "Mayer Multiple":
        return f"{value:.3f}×", 100 if value < 0.80 else 50 if value < 0.85 else 0
    if name == "Cycle Clock":
        return f"{value:.0f}d / {value / 7:.1f}w", 100 if 385 <= value <= 420 else 0
    if name == "Total Stablecoin Market Cap":
        change_label = f"{change:+.2f}% / 30d" if change is not None else "30d: Data Unavailable"
        points = None if change is None else 100 if change >= 0 else 0
        return f"${value / 1e9:.2f}B ({change_label})", points
    return f"{value:+,.2f} BTC", 100 if value < 0 else 0
