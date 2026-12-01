"""Public report and market feeds with their source-specific reporting calendars."""

import csv
import io
import json
from math import isfinite
import re
import zipfile
from xml.etree import ElementTree
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from html import unescape
from html.parser import HTMLParser

from market_series import daily_values, daily_window, utc_day

BG_REPORTS = "https://bgeometrics.com/reports/daily"
ETF_CSV = "https://21btc.cc/etf/flows.csv"
ETF = "https://farside.co.uk/bitcoin-etf-flow-all-data/"
OI = "https://liqwall.com/open-interest/btc"
COST = "https://btcbtfd.com/bitcoin-production-cost"
FED_ODDS = "https://cdes.com/dashboards/fed-rates"
BEA_RELEASES = "https://www.bea.gov/news/current-releases"
BLS_CPI_SERIES = "CUSR0000SA0"
BLS_CPI = "https://api.bls.gov/publicAPI/v2/timeseries/data/" + BLS_CPI_SERIES
BLS_CPI_RELEASE = "https://www.bls.gov/news.release/cpi.nr0.htm"
NASDAQ = "https://query1.finance.yahoo.com/v8/finance/chart/%5EIXIC?range=3mo&interval=1d"
TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
            "?data=daily_treasury_yield_curve&field_tdr_date_value=")
TREASURY_MIRROR = "https://fedgazette.com/fed-data/treasury-yields.json"
TARIFFS_ETRX = "https://etrxindex.com/latest.json"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
FRED_SERIES = ("PCEPI", "PCEPILFE", "NASDAQCOM", "DFEDTARU")


class TableRows(HTMLParser):
    def __init__(self, table_class):
        super().__init__()
        self.table_class = table_class
        self.rows = []
        self.in_table = False
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            classes = dict(attrs).get("class", "").split()
            self.in_table = self.table_class is None or self.table_class in classes
        if self.in_table:
            if tag == "tr":
                self.row = []
            elif tag == "td" and self.row is not None:
                self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None:
            self.row.append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append(self.row)
            self.row = None
        elif tag == "table":
            self.in_table = False


def table_rows(raw, table_class=None):
    parser = TableRows(table_class)
    parser.feed(raw.decode("utf-8", errors="replace"))
    return parser.rows


def make_reading(day, value, points, source, values, period="30 days"):
    window = sorted(d for d in values if day - timedelta(days=30) <= d <= day)
    return day, value, points, source, window, [values[d] for d in window], period


SOPR_COLUMNS = {"STH SOPR": 6, "LTH SOPR / Realized Loss": 5}


def sopr_readings(today, download, metrics):
    histories = {name: {} for name in SOPR_COLUMNS}
    for metric in metrics:
        series = metric.get("trend_series") or {}
        if metric["name"] in histories and len(series.get("values", [])) == 31:
            last = date.fromisoformat(series["as_of"][:10])
            histories[metric["name"]].update(zip(daily_window(last, 31), series["values"]))

    def add_report(report_day):
        raw = download(f"{BG_REPORTS}/{report_day}.html", "BGeometrics daily report")
        rows = [row for row in table_rows(raw)
                if len(row) == 12 and re.fullmatch(r"\d{2}-\d{2}-\d{4}", row[0])]
        for name, column in SOPR_COLUMNS.items():
            histories[name].update(daily_values(
                rows, lambda r: datetime.strptime(r[0], "%d-%m-%Y").date(), lambda r: r[column],
            ))
        return bool(rows)

    latest_report = None
    for offset in range(1, 5):
        report = today - timedelta(days=offset)
        if add_report(report):
            latest_report = report
            break
    if latest_report is None:
        return dict.fromkeys(SOPR_COLUMNS)

    for offset in range(6, 31, 6):
        if all(values and all(day in values for day in daily_window(max(values), 31))
               for values in histories.values()):
            break
        add_report(latest_report - timedelta(days=offset))

    output = {}
    for name, values in histories.items():
        if not values:
            output[name] = None
            continue
        day = max(values)
        value = values[day]
        history = values if all(d in values for d in daily_window(day, 31)) else {}
        output[name] = make_reading(
            day, f"{value:.4f}", 100 if value < 1 else 50 if value <= 1.02 else 0,
            "BGeometrics public daily reports", history,
        )
    return output


def etf_csv_reading(raw):
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig", errors="replace")))
    values = daily_values(rows, lambda r: date.fromisoformat(r["date"]), lambda r: r["total"])
    return etf_summary(values, "Farside Investors · published 21bitcoin CSV")


def etf_reading(raw):
    rows = table_rows(raw, "etf")
    final_rows = [row for row in rows if len(row) >= 3 and not any("pending" in x.lower() for x in row)]

    def amount(row):
        cell = row[-1].replace(",", "")
        return "-" + cell[1:-1] if cell.startswith("(") and cell.endswith(")") else cell

    values = daily_values(final_rows, lambda r: datetime.strptime(r[0], "%d %b %Y").date(), amount)
    return etf_summary(values, "Farside Investors (U.S. spot ETF net flows)")


def etf_summary(values, source):
    if not values:
        return None
    day = max(values)
    week = sum(v for d, v in values.items() if 0 <= (day - d).days < 7)
    month = sum(v for d, v in values.items() if (d.year, d.month) == (day.year, day.month))
    def dollars(value, precision, unit):
        return f"{'-' if value < 0 else '+'}${abs(value):,.{precision}f}{unit}"

    label = (f"{dollars(values[day], 0, 'M')} 1d · {dollars(week / 1000, 3, 'B')} 7d · "
             f"{dollars(month / 1000, 3, 'B')} MTD")
    points = 100 if week >= 0 else 0
    return make_reading(day, label, points, source, values, "30 calendar days · reported sessions")


def oi_reading(raw):
    date_pattern = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}")
    rows = table_rows(raw, "all")
    values = daily_values(
        rows, lambda r: datetime.strptime(date_pattern.search(r[0]).group(), "%B %d, %Y").date()
        if date_pattern.search(r[0]) else None,
        lambda r: float(r[1].removeprefix("$").removesuffix("B")) if r[1].endswith("B") else None,
    )
    values.pop(None, None)
    if not values:
        return None
    day = max(values)
    window = {d: v for d, v in values.items() if 0 <= (day - d).days <= 30}
    span = (day - min(window)).days
    change = (values[day] / window[min(window)] - 1) * 100 if span >= 28 and window[min(window)] > 0 else None
    label = f"${values[day]:.1f}B"
    if change is not None:
        label += f" ({change:+.1f}% / {span}d)"
    # USD OI also falls with BTC price, so this supports at most a partial reset.
    points = None if change is None else 50 if change <= -15 else 0
    return make_reading(day, label, points, "Liqwall · covered BTC futures exchanges, USD", window, f"{len(window)} reported daily closes")


def cost_reading(raw, close):
    page = raw.decode("utf-8", errors="replace")
    match = re.search(r'Plotly\.newPlot\(\s*"cop-chart",\s*', page)
    if match is None:
        return None
    try:
        traces, _ = json.JSONDecoder().raw_decode(page[match.end():])
        trace = next((trace for trace in traces if trace.get("name") == "COP Total (est.)"), {})
    except (ValueError, TypeError, AttributeError):
        return None
    estimates = daily_values(
        zip(trace.get("x", []), trace.get("y", [])),
        lambda r: date.fromisoformat(r[0][:10]), lambda r: r[1],
    )
    ratios = {d: close[d] / v for d, v in estimates.items() if v > 0 and d in close}
    if not ratios:
        return None
    day = max(ratios)
    ratio = ratios[day]
    label = f"${estimates[day]:,.0f} · {ratio:.2f}× close/cost"
    source = "BTCBTFD all-in cost model · Kraken BTC/USD daily close"
    return make_reading(day, label, 100 if ratio < 1 else 0, source, ratios)


CVDD = "https://axeladlerjr.com/charts/bitcoin-cvdd/"


def cvdd_observation(raw):
    text = raw.decode("utf-8", errors="replace")
    reading = re.search(
        r'As of\s*<time\s+datetime="(\d{4}-\d{2}-\d{2})"[^>]*>[^<]*</time>\s*,\s*CVDD is\s*<b>\$([\d,]+(?:\.\d+)?)</b>',
        text,
    )
    if reading:
        try:
            day, value = date.fromisoformat(reading[1]), float(reading[2].replace(",", ""))
        except ValueError:
            return None
        if value > 0:
            return day, value
    return None


def page_text(raw):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", raw.decode("utf-8", errors="replace"))).split())


def fed_futures_reading(raw, today):
    text = page_text(raw)
    dated = re.search(r"30-Day Fed Funds futures\s*\(closes to ([A-Z][a-z]{2} \d{1,2}, \d{4}),", text)
    odds = re.search(r"Fed funds futures price a (\d{1,3})% chance of a (\d+) bp (hike|cut)", text)
    if not dated or not odds:
        return None
    try:
        day = datetime.strptime(dated[1], "%b %d, %Y").date()
    except ValueError:
        return None
    probability, step, direction = int(odds[1]), int(odds[2]), odds[3]
    if not 0 <= (today - day).days <= 5 or not 0 <= probability <= 100:
        return None
    return day, probability, step, direction


def cpi_change(values, today, source):
    months = {month: value for month, value in values.items()
              if month <= today.replace(day=1) and value > 0}
    if not months:
        return None
    latest = max(months)
    previous = (latest - timedelta(days=1)).replace(day=1)
    if previous not in months:
        return None
    return latest, (months[latest] / months[previous] - 1) * 100, source


def read_cpi(download, today):
    raw = download(BLS_CPI, "BLS CPI public API")
    try:
        payload = json.loads(raw)
        series = payload["Results"]["series"] if payload["status"] == "REQUEST_SUCCEEDED" else []
        rows = next((item["data"] for item in series if item["seriesID"] == BLS_CPI_SERIES), [])
    except (ValueError, KeyError, TypeError):
        rows = []
    months = daily_values(
        rows, lambda row: date(int(row["year"]), int(row["period"][1:]), 1),
        lambda row: row["value"],
    )
    monthly = cpi_change(months, today, "BLS public API · " + BLS_CPI_SERIES)
    if monthly is not None:
        return cpi_snapshot(monthly, BLS_CPI)

    release = page_text(download(BLS_CPI_RELEASE, "BLS CPI release"))
    headline = re.search(r"CONSUMER PRICE INDEX\s*[-–—]\s*([A-Z]+ \d{4})", release)
    change = re.search(
        r"Urban Consumers \(CPI-U\) (increased|decreased|was unchanged)"
        r"(?: ([\d.]+) percent)? on a seasonally adjusted basis in ([A-Za-z]+)",
        release,
    )
    if headline and change:
        try:
            month = datetime.strptime(headline[1].title(), "%B %Y").date()
            value = float(change[2] or 0) * (-1 if change[1] == "decreased" else 1)
        except ValueError:
            pass
        else:
            if month.strftime("%B") == change[3] and month <= today:
                return cpi_snapshot((month, value, "BLS CPI release"), BLS_CPI_RELEASE)

    csv_data = download(FRED + "CPIAUCSL", "FRED CPI fallback")
    rows = csv.DictReader(io.StringIO(csv_data.decode("utf-8-sig", errors="replace")))
    months = daily_values(rows, lambda row: date.fromisoformat(row["observation_date"]),
                          lambda row: row["CPIAUCSL"])
    monthly = cpi_change(months, today, "BLS via FRED · CPIAUCSL")
    return cpi_snapshot(monthly, FRED + "CPIAUCSL") if monthly is not None else None


def cpi_snapshot(monthly, url):
    month, value, source = monthly
    return {"as_of": month.isoformat(), "value": value, "source": source, "url": url}


def fred_rows(download, today):
    def fetch_series(code):
        raw = download(FRED + code, "FRED " + code)
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig", errors="replace")))
        return list(reader) if code in (reader.fieldnames or []) else []

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = {code: data for code, data in zip(FRED_SERIES, pool.map(fetch_series, FRED_SERIES))}
    if all(rows[code] for code in ("PCEPI", "PCEPILFE", "NASDAQCOM")):
        return rows

    since = today.replace(day=1) - timedelta(days=470)
    raw = download(FRED + ",".join(FRED_SERIES) + f"&cosd={since}", "FRED archive")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            fallback = [row for name in archive.namelist() if name.endswith(".csv")
                        for row in csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig")))]
    except (zipfile.BadZipFile, UnicodeDecodeError):
        fallback = []
    return {code: data or fallback for code, data in rows.items()}


def us10y_observation(download, today):
    xml_url = TREASURY + str(today.year)
    xml = download(xml_url, "U.S. Treasury")
    try:
        feed = ElementTree.fromstring(xml)
        observations = daily_values(
            feed.iterfind(".//{*}properties"),
            lambda row: date.fromisoformat((row.findtext("{*}NEW_DATE") or "")[:10]),
            lambda row: row.findtext("{*}BC_10YEAR"),
        )
    except ElementTree.ParseError:
        observations = {}
    observation = select_yield(observations, today, "U.S. Treasury", xml_url)
    if observation is not None:
        return observation

    mirror = download(TREASURY_MIRROR, "Treasury rate mirror via Fed Gazette")
    try:
        payload = json.loads(mirror)
        rows = [payload["latest"], *payload.get("history", [])] if payload.get("ok") is True and payload.get("source") == "U.S. Department of the Treasury" else []
    except (ValueError, KeyError, TypeError, AttributeError):
        rows = []
    observations = daily_values(
        rows, lambda row: datetime.strptime(row["date"], "%m/%d/%Y").date(), lambda row: row["10 Yr"],
    )
    observation = select_yield(observations, today, "U.S. Treasury via Fed Gazette", TREASURY_MIRROR)
    if observation is not None:
        return observation

    start = today - timedelta(days=14)
    fred_url = FRED + f"DGS10&cosd={start}"
    raw = download(fred_url, "FRED 10-year yield fallback")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig", errors="replace")))
    observations = daily_values(rows, lambda row: date.fromisoformat(row["observation_date"]),
                                lambda row: row["DGS10"])
    return select_yield(observations, today, "FRED · DGS10", fred_url)


def select_yield(values, today, source, url):
    latest = max((day for day in values if 0 <= (today - day).days <= 7), default=None)
    if latest is not None:
        return {"as_of": latest.isoformat(), "value": values[latest], "source": source, "url": url}
    return None


def tariff_observation(download, today):
    raw = download(TARIFFS_ETRX, "ETRX US effective tariffs")
    try:
        data = json.loads(raw)
        if data.get("index") != "ETRX":
            return None
        row = next(item for item in data["series"] if item["id"] == "ETRX-US")
        month = date.fromisoformat(data["data_month"] + "-01")
        rate = float(row["rate"])
    except (ValueError, KeyError, StopIteration, TypeError, AttributeError):
        return None
    if not isfinite(rate) or rate < 0 or not 0 <= (today - month).days <= 120:
        return None
    observation = {
        "as_of": month.isoformat(), "value": rate * 100,
        "source": "ETRX · Census imports, excluding HS 98/99", "url": TARIFFS_ETRX,
    }
    try:
        next_release = date.fromisoformat((data.get("next_print") or {}).get("release"))
    except (TypeError, ValueError, AttributeError):
        return observation
    observation["next_release"] = next_release.isoformat()
    return observation


def refresh_context(today, download, previous):
    providers = {
        "us10y": us10y_observation,
        "us_effective_tariffs": tariff_observation,
        "cpi": read_cpi,
    }
    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        pending = {key: pool.submit(fetch, download, today) for key, fetch in providers.items()}
        candidates = {key: future.result() for key, future in pending.items()}
    for key, candidate in candidates.items():
        saved = previous.get(key)
        if candidate is not None and (saved is None or candidate["as_of"] >= saved["as_of"]):
            next_release = candidate.get("next_release")
            cpi_expired = key == "cpi" and (today - date.fromisoformat(candidate["as_of"])).days > 75
            expired = cpi_expired or (next_release and next_release < today.isoformat())
            status = "stale" if expired else "current"
            previous[key] = {**candidate, "status": status}
        elif saved is not None:
            previous[key] = {**saved, "status": "stale"}


def context_label(snapshot, label, date_format, value_format=".2f", suffix=""):
    if snapshot is None:
        return f"{label}: Data Unavailable"
    date_label = date.fromisoformat(snapshot["as_of"]).strftime(date_format)
    stale = " · Stale" if snapshot["status"] == "stale" else ""
    return f"{label} {snapshot['value']:{value_format}}%{suffix} ({date_label}{stale})"


def macro_reading(rows, futures, today, context):
    def series(code):
        return daily_values(rows.get(code), lambda r: date.fromisoformat(r["observation_date"]), lambda r: r[code])

    pce, core, nasdaq = (series(code) for code in ("PCEPI", "PCEPILFE", "NASDAQCOM"))
    if not all((pce, core, nasdaq)):
        return None
    inflation_day = min(max(pce), max(core))
    previous_year = inflation_day.replace(year=inflation_day.year - 1)
    if any(d not in values or values[d] <= 0 for values in (pce, core) for d in (inflation_day, previous_year)):
        return None
    total, underlying = ((values[inflation_day] / values[previous_year] - 1) * 100 for values in (pce, core))
    fed = series("DFEDTARU")
    fed_label = f"Fed target upper {fed[max(fed)]:.2f}% ({max(fed):%d %b}) · " if fed else ""
    prior_month = (inflation_day - timedelta(days=1)).replace(day=1)
    prior_year = prior_month.replace(year=prior_month.year - 1)
    previous_core = (
        (core[prior_month] / core[prior_year] - 1) * 100
        if core.get(prior_year, 0) > 0 and prior_month in core else None
    )
    source = "FRED · BEA PCE, Federal Reserve target rate and Nasdaq trend"
    return macro_summary(
        inflation_day, total, underlying, previous_core, nasdaq,
        context, fed_label, futures, source,
    )


def macro_summary(inflation_day, total, underlying, previous_core, nasdaq, context,
                  fed_label, futures, source):
    day = max(nasdaq)
    equity_window = [d for d in nasdaq if day - timedelta(days=30) <= d <= day]
    equity_change = (nasdaq[day] / nasdaq[min(equity_window)] - 1) * 100
    odds_label = "Fed futures odds: Data Unavailable"
    points = None
    if futures:
        odds_day, probability, step, direction = futures
        odds_label = f"Fed futures: {probability}% {step} bp {direction} ({odds_day:%d %b})"
        cooling = previous_core is not None and underlying < previous_core
        if direction == "hike" and probability >= 75:
            points = 0
        elif direction == "cut" and probability >= 75 and cooling and equity_change >= 0:
            points = 100
        elif direction == "cut" and probability >= 50:
            points = 50
    cpi_label = context_label(context.get("cpi"), "CPI", "%b %Y", "+.1f", " m/m")
    yield_label = context_label(context.get("us10y"), "US10Y", "%d %b")
    tariffs_label = context_label(context.get("us_effective_tariffs"), "US effective tariffs", "%b %Y")
    for key, label in (("us10y", "US10Y"), ("us_effective_tariffs", "Tariffs"), ("cpi", "CPI")):
        if key in context:
            source += f" · {label}: {context[key]['source']}"
    label = (f"PCE {total:.1f}% / core {underlying:.1f}% y/y ({inflation_day:%b %Y}) · "
             f"{cpi_label} · {fed_label}"
             f"Nasdaq {equity_change:+.1f}% (30d window) · "
             f"{yield_label} · "
             f"{odds_label} · {tariffs_label}")
    if futures:
        source += " · CDES Fed-funds-futures estimate"
    return make_reading(day, label, points, source, nasdaq, "30 calendar days · Nasdaq trading closes")


def macro_direct(download, today, fed_page, futures, context):
    sources = ((BEA_RELEASES, "BEA releases"), (NASDAQ, "Nasdaq via Yahoo"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        releases, quotes = pool.map(lambda pair: download(*pair), sources)
    path = re.search(rb'href="(/news/\d{4}/personal-income-and-outlays-[a-z]+-\d{4})"', releases)
    if not path:
        return None
    bea = page_text(download("https://www.bea.gov" + path[1].decode("ascii"), "BEA PCE release"))
    headline = re.search(r"From (?:the same month )?one year ago, the PCE price index for ([A-Z][a-z]+) (increased|decreased) ([\d.]+) percent", bea)
    core_pattern = r"Excluding food and energy, the PCE price index (increased|decreased) ([\d.]+) percent from one year ago"
    core = re.search(core_pattern, bea)
    if not headline or not core:
        return None

    try:
        inflation_day = datetime.strptime(headline[1] + " " + path[1][-4:].decode("ascii"), "%B %Y").date()
        report = json.loads(quotes)["chart"]["result"][0]
        total = float(headline[3]) * (1 if headline[2] == "increased" else -1)
        underlying = float(core[2]) * (1 if core[1] == "increased" else -1)
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    quote = report["indicators"]["quote"][0]
    nasdaq = daily_values(
        zip(report["timestamp"], quote["close"]), lambda r: utc_day(r[0]), lambda r: r[1],
    )
    nasdaq = {d: v for d, v in nasdaq.items() if d < today and v > 0}
    if not nasdaq:
        return None

    target = re.search(r"Fed funds target ([\d.]+[–-][\d.]+%)", page_text(fed_page))
    fed_label = f"Fed target {target[1]} · " if target else ""
    previous_core = None
    if futures and futures[1] >= 75 and futures[3] == "cut":
        prior_month = inflation_day - timedelta(days=1)
        prior_path = f"/news/{prior_month.year}/personal-income-and-outlays-{prior_month:%B}-{prior_month.year}".lower()
        prior = re.search(core_pattern, page_text(download("https://www.bea.gov" + prior_path, "Prior BEA PCE release")))
        if prior:
            previous_core = float(prior[2]) * (1 if prior[1] == "increased" else -1)
    source = "BEA release, Nasdaq via Yahoo Finance, Fed target via CDES"
    return macro_summary(
        inflation_day, total, underlying, previous_core, nasdaq, context,
        fed_label, futures, source,
    )


def read_extended(today, download, close, metrics, context):
    result = sopr_readings(today, download, metrics)
    etf = etf_csv_reading(download(ETF_CSV, "Farside CSV via 21bitcoin"))
    if etf is None or (today - etf[0]).days > 5:
        etf = etf_reading(download(ETF, "Farside")) or etf
    fed_page = download(FED_ODDS, "CDES Fed futures")
    futures = fed_futures_reading(fed_page, today)
    refresh_context(today, download, context)
    macro = macro_direct(download, today, fed_page, futures, context)
    if macro is None:
        macro = macro_reading(fred_rows(download, today), futures, today, context)
    result.update({
        "U.S. Spot Bitcoin ETF Flows": etf,
        "Futures Open Interest": oi_reading(download(OI, "Liqwall")),
        "Est. Production Cost & Ratio": cost_reading(download(COST, "BTCBTFD"), close),
        "Rates, Inflation & Risk Assets": macro,
    })
    return result
