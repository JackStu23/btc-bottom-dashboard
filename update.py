import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DATA_PATH = Path("data.json")


def fetch_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
    berlin_now = datetime.now(ZoneInfo("Europe/Berlin"))
    if os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch" and berlin_now.hour not in (9, 21):
        print(f"Skipping: Berlin time is {berlin_now.strftime('%H:%M')} (target: 09:00 and 21:00).")
        return

    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.strftime("%-d %B %Y")
    time_str = now_utc.strftime("%H:%M UTC")

    try:
        cg = fetch_json(
            "https://api.coingecko.com/api/v3/coins/bitcoin?localization=false&tickers=false&market_data=true&community_data=false&developer_data=false"
        )
        spot = float(cg["market_data"]["current_price"]["usd"])
        chg_30d = cg["market_data"].get("price_change_percentage_30d_in_currency", {}).get("usd")
        data["meta"]["spot_price"] = f"${spot:,.2f}"
        if chg_30d is not None:
            data["meta"]["monthly_change"] = f"{chg_30d:+.2f}%"
    except Exception:
        pass

    try:
        fng = fetch_json("https://api.alternative.me/fng/?limit=2")
        latest_fng = int(fng["data"][0]["value"])
        for m in data["metrics"]:
            if m["name"] == "Crypto Fear & Greed Index":
                m["value"] = f"{latest_fng} ({now_utc.strftime('%-d %b')})"
                m["status"] = "Triggered" if latest_fng <= 20 else "Near Trigger"
                m["color"] = "green" if latest_fng <= 20 else "ochre"
    except Exception:
        pass

    data["meta"]["date"] = date_str
    data["meta"]["time_utc"] = time_str

    b = data["scores"]["buckets"]
    for k in ("b1", "b2", "b3", "b4", "b5"):
        b[k]["weighted"] = round(float(b[k]["score"]) * float(b[k]["weight"]), 2)

    internal_raw = (b["b1"]["weighted"] + b["b2"]["weighted"] + b["b3"]["weighted"]) / 0.60
    external_raw = (b["b4"]["weighted"] + b["b5"]["weighted"]) / 0.40
    composite_raw = b["b1"]["weighted"] + b["b2"]["weighted"] + b["b3"]["weighted"] + b["b4"]["weighted"] + b["b5"]["weighted"]

    data["scores"]["internal"] = round(internal_raw, 2)
    data["scores"]["external"] = round(external_raw, 2)
    data["scores"]["composite"] = round(composite_raw, 2)
    data["scores"]["phase_label"] = get_phase(data["scores"]["composite"])

    DATA_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()