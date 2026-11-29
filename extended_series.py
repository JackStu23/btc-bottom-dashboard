"""Public report and market feeds with their source-specific reporting calendars."""

import csv
import io
import json
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from html import unescape
from html.parser import HTMLParser

from market_series import daily_values, daily_window

BG_REPORTS = "https://bgeometrics.com/reports/daily"
ETF_CSV = "https://21btc.cc/etf/flows.csv"
ETF = "https://farside.co.uk/bitcoin-etf-flow-all-data/"
OI = "https://liqwall.com/open-interest/btc"
COST = "https://btcbtfd.com/bitcoin-production-cost"
FED_ODDS = "https://cdes.com/dashboards/fed-rates"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
FRED_SERIES = ("PCEPI", "PCEPILFE", "CPIAUCSL", "NASDAQCOM", "DGS10", "DFEDTARU")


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


def fed_futures_reading(raw, today):
    page = raw.decode("utf-8", errors="replace")
    text = " ".join(unescape(re.sub(r"<[^>]+>", " ", page)).split())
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


def fred_rows(download, today):
    def fetch_series(code):
        raw = download(FRED + code, "FRED " + code)
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig", errors="replace")))
        return list(reader) if code in (reader.fieldnames or []) else []

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = {code: data for code, data in zip(FRED_SERIES, pool.map(fetch_series, FRED_SERIES))}
    if all(rows[code] for code in ("PCEPI", "PCEPILFE", "NASDAQCOM", "DGS10")):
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


def macro_reading(rows, futures):
    def series(code):
        return daily_values(rows.get(code), lambda r: date.fromisoformat(r["observation_date"]), lambda r: r[code])

    pce, core, nasdaq, treasury = (series(code) for code in ("PCEPI", "PCEPILFE", "NASDAQCOM", "DGS10"))
    if not all((pce, core, nasdaq, treasury)):
        return None
    inflation_day, day, rate_day = min(max(pce), max(core)), max(nasdaq), max(treasury)
    previous_year = inflation_day.replace(year=inflation_day.year - 1)
    if any(d not in values or values[d] <= 0 for values in (pce, core) for d in (inflation_day, previous_year)):
        return None
    total, underlying = ((values[inflation_day] / values[previous_year] - 1) * 100 for values in (pce, core))
    equity_window = [d for d in nasdaq if day - timedelta(days=30) <= d <= day]
    equity_change = (nasdaq[day] / nasdaq[min(equity_window)] - 1) * 100
    cpi = series("CPIAUCSL")
    cpi_label = ""
    if cpi:
        day_cpi = max(cpi)
        year_ago = day_cpi.replace(year=day_cpi.year - 1)
        if cpi.get(year_ago, 0) > 0:
            cpi_yoy = (cpi[day_cpi] / cpi[year_ago] - 1) * 100
            cpi_label = f"CPI {cpi_yoy:.1f}% y/y ({day_cpi:%b %Y}) · "
        else:
            prior_month = (day_cpi - timedelta(days=1)).replace(day=1)
            if cpi.get(prior_month, 0) > 0:
                cpi_mom = (cpi[day_cpi] / cpi[prior_month] - 1) * 100
                cpi_label = f"CPI {cpi_mom:+.1f}% m/m ({day_cpi:%b %Y}) · "
    fed = series("DFEDTARU")
    fed_label = f"Fed target upper {fed[max(fed)]:.2f}% ({max(fed):%d %b}) · " if fed else ""
    odds_label = "Fed futures odds: Data Unavailable"
    points = None
    if futures:
        odds_day, probability, step, direction = futures
        odds_label = f"Fed futures: {probability}% {step} bp {direction} ({odds_day:%d %b})"
        prior_month = (inflation_day - timedelta(days=1)).replace(day=1)
        prior_year = prior_month.replace(year=prior_month.year - 1)
        previous_core = (core[prior_month] / core[prior_year] - 1) * 100 if core.get(prior_year, 0) > 0 and prior_month in core else None
        cooling = previous_core is not None and underlying < previous_core
        if direction == "hike" and probability >= 75:
            points = 0
        elif direction == "cut" and probability >= 75 and cooling and equity_change >= 0:
            points = 100
        elif direction == "cut" and probability >= 50:
            points = 50
    label = (f"PCE {total:.1f}% / core {underlying:.1f}% y/y ({inflation_day:%b %Y}) · "
             f"{cpi_label}{fed_label}"
             f"Nasdaq {equity_change:+.1f}% (30d window) · "
             f"US10Y {treasury[rate_day]:.2f}% ({rate_day:%d %b}) · "
             f"{odds_label} · Tariffs: Data Unavailable")
    source = "FRED · BEA PCE, BLS CPI, Federal Reserve target rate, Nasdaq trend and U.S. Treasury yield"
    if futures:
        source += " · CDES Fed-funds-futures estimate"
    return make_reading(day, label, points, source, nasdaq, "30 calendar days · Nasdaq trading closes")


def read_extended(today, download, close, metrics):
    result = sopr_readings(today, download, metrics)
    etf = etf_csv_reading(download(ETF_CSV, "Farside CSV via 21bitcoin"))
    if etf is None or (today - etf[0]).days > 5:
        etf = etf_reading(download(ETF, "Farside")) or etf
    result.update({
        "U.S. Spot Bitcoin ETF Flows": etf,
        "Futures Open Interest": oi_reading(download(OI, "Liqwall")),
        "Est. Production Cost & Ratio": cost_reading(download(COST, "BTCBTFD"), close),
        "Rates, Inflation & Risk Assets": macro_reading(
            fred_rows(download, today),
            fed_futures_reading(download(FED_ODDS, "CDES Fed futures"), today),
        ),
    })
    return result
