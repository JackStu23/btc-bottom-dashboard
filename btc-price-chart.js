(() => {
  const panel = document.getElementById("btc-chart");
  const surface = document.getElementById("btc-chart-interaction");
  const axes = document.getElementById("btc-chart-axes");
  const candles = document.getElementById("btc-chart-candles");
  const levels = document.getElementById("btc-chart-levels");
  const guide = document.getElementById("btc-chart-guide");
  const reading = document.getElementById("btc-chart-reading");
  const source = document.getElementById("btc-chart-source");
  const rangeButtons = [...panel.querySelectorAll("[data-range]")];
  const intervalButtons = [...panel.querySelectorAll("[data-interval]")];
  const zoomButtons = [...panel.querySelectorAll("[data-chart-zoom]")];
  const reset = panel.querySelector("[data-chart-reset]");

  const day = 86400;
  const ranges = {
    "4H": {preferred: "1h", duration: 4 * 3600},
    "1D": {preferred: "1h", duration: day},
    "7D": {preferred: "1h", duration: 7 * day},
    "30D": {preferred: "4h", duration: 30 * day},
    "90D": {preferred: "4h", duration: 90 * day},
    "1Y": {preferred: "1d", duration: 365 * day},
    "5Y": {preferred: "1w", years: 5},
  };
  const intervals = {
    "1h": {seconds: 3600, label: "1 h"},
    "4h": {seconds: 4 * 3600, label: "4 h"},
    "1d": {seconds: day, label: "1 day"},
    "1w": {seconds: 7 * day, label: "1 week"},
  };
  const plot = {left: 5, right: 410, top: 8, bottom: 422};
  const width = plot.right - plot.left;
  const clamp = (value, min, max) => Math.min(Math.max(value, min), max);
  const number = new Intl.NumberFormat("en-US", {maximumFractionDigits: 0});
  const price = new Intl.NumberFormat("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: 2,
  });
  const hourFormat = new Intl.DateTimeFormat("en-GB", {
    hour: "2-digit", minute: "2-digit", timeZone: "UTC", hourCycle: "h23",
  });
  const dayFormat = new Intl.DateTimeFormat("en-GB", {
    day: "numeric", month: "short", timeZone: "UTC",
  });
  const monthFormat = new Intl.DateTimeFormat("en-GB", {
    month: "short", year: "numeric", timeZone: "UTC",
  });
  const stamp = time => new Date(time * 1000).toISOString().slice(0, 16).replace("T", " ");

  let series = {};
  let range = "30D";
  let intervalChoice = "auto";
  let points = [];
  let floorLevels = [];
  let interval = 0;
  let minTime = 0;
  let maxTime = 0;
  let from = 0;
  let to = 0;
  const pointers = new Map();

  function rangeStart(end, config) {
    if (!config.years) return end - config.duration;
    const start = new Date(end * 1000);
    return start.setUTCFullYear(start.getUTCFullYear() - config.years) / 1000;
  }

  function historyBounds(key) {
    const candles = series[key]?.candles;
    return candles?.length
      ? [candles[0][0] - intervals[key].seconds, candles.at(-1)[0]]
      : null;
  }

  function automaticInterval(config) {
    const preferred = config.preferred;
    const keys = [preferred, ...Object.keys(intervals).filter(key => key !== preferred)];
    let longest = preferred;
    let longestSpan = 0;
    for (const key of keys) {
      const bounds = historyBounds(key);
      if (!bounds) continue;
      const [start, end] = bounds;
      if (start <= rangeStart(end, config) &&
          (key === preferred || intervals[key].seconds <= (config.duration ?? Infinity))) return key;
      if (end - start > longestSpan) {
        longestSpan = end - start;
        longest = key;
      }
    }
    return longest;
  }

  function selectRange(nextRange) {
    range = nextRange;
    const config = ranges[range];
    const autoKey = automaticInterval(config);
    const intervalKey = intervalChoice === "auto" ? autoKey : intervalChoice;
    const {seconds, label} = intervals[intervalKey];
    interval = seconds;
    const item = series[intervalKey];
    points = item?.candles ?? [];
    maxTime = points.at(-1)?.[0] ?? 0;
    const requestedStart = rangeStart(maxTime, config);
    const availableStart = historyBounds(intervalKey)?.[0] ?? 0;
    minTime = points.length ? Math.max(availableStart, Math.min(requestedStart, maxTime - interval)) : 0;
    from = minTime;
    to = maxTime;
    for (const button of rangeButtons) {
      button.setAttribute("aria-pressed", String(button.dataset.range === range));
    }
    for (const button of intervalButtons) {
      button.setAttribute("aria-pressed", String(button.dataset.interval === intervalChoice));
    }
    const autoHint = autoKey !== intervalKey && historyBounds(autoKey)?.[0] < availableStart
      ? " · select Auto for more history" : "";
    const coverage = availableStart > requestedStart
      ? ` · history starts ${stamp(availableStart)} UTC${autoHint}`
      : requestedStart > maxTime - interval ? " · showing one full candle" : "";
    source.textContent = points.length
      ? ` · ${label} OHLC · ${item.stale ? "Stale · " : ""}through ${stamp(maxTime)} UTC${coverage}` : "";
    draw();
  }

  function candleReading([time, open, high, low, close]) {
    reading.textContent = `${stamp(time)} UTC · O ${price.format(open)} · H ${price.format(high)} · L ${price.format(low)} · C ${price.format(close)}`;
  }

  function candleWidth() {
    return clamp(interval / (to - from) * width * 0.68, 0.45, 17);
  }

  function candleX(time) {
    const body = candleWidth();
    return plot.left + body / 2 + (time - from) / (to - from) * (width - body);
  }

  function draw() {
    guide.setAttribute("visibility", "hidden");
    const span = to - from;
    zoomButtons[0].disabled = !span || span >= maxTime - minTime;
    zoomButtons[1].disabled = !span || span <= Math.min(interval * 7, maxTime - minTime);
    reset.disabled = !span || (from === minTime && to === maxTime);
    const visible = points.filter(([time]) => time > from && time <= to);
    if (!span || !visible.length) {
      candles.replaceChildren();
      levels.replaceChildren();
      axes.replaceChildren();
      reading.textContent = "Data Unavailable";
      return;
    }

    const levelValues = floorLevels.map(({value}) => value);
    const low = Math.min(...visible.map(candle => candle[3]), ...levelValues);
    const high = Math.max(...visible.map(candle => candle[2]), ...levelValues);
    const step = Math.max(100, Math.ceil(Math.max(high - low, 1) / 500) * 100);
    const yMin = Math.floor(low / step) * step - step * 0.18;
    const yMax = Math.ceil(high / step) * step + step * 0.18;
    const bodyWidth = candleWidth();
    const y = value => plot.bottom - (value - yMin) / (yMax - yMin) * (plot.bottom - plot.top);

    candles.innerHTML = visible.map(([time, open, high, low, close]) => {
      const px = candleX(time);
      const upper = y(Math.max(open, close));
      const bodyHeight = Math.max(0.55, Math.abs(y(open) - y(close)));
      const color = close >= open ? "var(--green)" : "var(--red)";
      return `<g data-candle-end="${time}" color="${color}">
        <line x1="${px}" x2="${px}" y1="${y(high)}" y2="${y(low)}" stroke="currentColor" stroke-width=".8"/>
        <rect x="${px - bodyWidth / 2}" y="${upper}" width="${bodyWidth}" height="${bodyHeight}" fill="currentColor"/>
      </g>`;
    }).join("");

    levels.innerHTML = floorLevels.map(({key, value, color}) => {
      const row = y(value);
      return `<line data-floor="${key}" x1="${plot.left}" x2="${plot.right}" y1="${row}" y2="${row}"
        stroke="${color}" stroke-width="1.7" stroke-dasharray="6 4"/>`;
    }).join("");

    const grid = [];
    for (let value = Math.ceil(yMin / step) * step; value <= yMax; value += step) {
      const row = y(value);
      grid.push(`<path d="M${plot.left} ${row}H${plot.right}" stroke="#E4E1D9"/>
        <text x="417" y="${row + 4}">$${number.format(value)}</text>`);
    }
    const format = span <= 2 * day ? hourFormat : span > 330 * day ? monthFormat : dayFormat;
    axes.innerHTML = grid.join("") + [0, 0.33, 0.67, 1].map((fraction, index) =>
      `<text x="${plot.left + fraction * width}" y="442"
        text-anchor="${["start", "middle", "middle", "end"][index]}">${format.format((from + fraction * span) * 1000)}</text>`
    ).join("");
    candleReading(visible.at(-1));
  }

  function setView(start, span) {
    const total = maxTime - minTime;
    if (!total) return;
    const duration = clamp(span, Math.min(interval * 7, total), total);
    from = clamp(start, minTime, maxTime - duration);
    to = from + duration;
    draw();
  }

  function zoom(factor, anchor) {
    const span = to - from;
    if (!span) return;
    const duration = clamp(span * factor, Math.min(interval * 7, maxTime - minTime), maxTime - minTime);
    setView(from + (span - duration) * anchor, duration);
  }

  function fraction(clientX) {
    const rect = surface.getBoundingClientRect();
    return clamp((clientX - rect.left) / rect.width, 0, 1);
  }

  function showReading(event) {
    if (!points.length || to <= from) return;
    const cursor = from + fraction(event.clientX) * (to - from);
    const nearest = points.filter(([time]) => time > from && time <= to)
      .reduce((best, point) => !best || Math.abs(point[0] - cursor) < Math.abs(best[0] - cursor) ? point : best, null);
    if (!nearest) return;
    const x = candleX(nearest[0]);
    for (const key of ["x1", "x2"]) guide.setAttribute(key, x);
    guide.setAttribute("y1", plot.top);
    guide.setAttribute("y2", plot.bottom);
    guide.setAttribute("visibility", "visible");
    candleReading(nearest);
  }

  surface.addEventListener("wheel", event => {
    if (!points.length || !event.deltaY) return;
    event.preventDefault();
    const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 200 : 1);
    zoom(Math.exp(clamp(delta * 0.006, -0.75, 0.75)), fraction(event.clientX));
  }, {passive: false});

  surface.addEventListener("pointerdown", event => {
    if (!points.length || event.button !== 0 || pointers.size >= 2) return;
    pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
    surface.setPointerCapture(event.pointerId);
  });
  surface.addEventListener("pointermove", event => {
    const previous = pointers.get(event.pointerId);
    if (!previous) {
      if (!pointers.size && event.pointerType === "mouse") showReading(event);
      return;
    }
    const next = {x: event.clientX, y: event.clientY};
    pointers.set(event.pointerId, next);
    const other = [...pointers].find(([id]) => id !== event.pointerId)?.[1];
    if (other) {
      const gap = Math.hypot(next.x - other.x, next.y - other.y);
      const oldGap = Math.hypot(previous.x - other.x, previous.y - other.y);
      if (gap > 4 && oldGap > 4) zoom(oldGap / gap, fraction((next.x + other.x) / 2));
    } else {
      const span = to - from;
      setView(from - (fraction(next.x) - fraction(previous.x)) * span, span);
    }
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
    surface.addEventListener(name, event => pointers.delete(event.pointerId));
  }
  surface.addEventListener("pointerleave", draw);
  surface.addEventListener("keydown", event => {
    if (["+", "=", "-"].includes(event.key)) {
      event.preventDefault();
      zoom(event.key === "-" ? 1.5 : 2 / 3, 0.5);
    } else if (["ArrowLeft", "ArrowRight"].includes(event.key)) {
      event.preventDefault();
      const span = to - from;
      setView(from + span * (event.key === "ArrowLeft" ? -0.2 : 0.2), span);
    }
  });

  for (const button of rangeButtons) {
    button.addEventListener("click", () => selectRange(button.dataset.range));
  }
  for (const button of intervalButtons) {
    button.addEventListener("click", () => {
      intervalChoice = button.dataset.interval;
      selectRange(range);
    });
  }
  for (const button of zoomButtons) {
    button.addEventListener("click", () => zoom(button.dataset.chartZoom === "in" ? 2 / 3 : 1.5, 0.5));
  }
  reset.addEventListener("click", () => selectRange(range));
  window.renderBtcPriceChart = (data, floors = {}) => {
    series = data ?? {};
    floorLevels = [];
    for (const [key, id, label, color] of [
      ["structural", "btc-chart-structural", "Structural Floor", "var(--green)"],
      ["tail_risk", "btc-chart-tail", "Tail Risk", "var(--red)"],
    ]) {
      const node = document.getElementById(id);
      const value = Number(floors[key + "_value_usd"] ??
        String(floors[key] ?? "").replace(/[~$,\s]/g, ""));
      node.hidden = !Number.isFinite(value) || value <= 0;
      if (!node.hidden) {
        const status = floors.freshness?.[key];
        node.textContent = `${label}: $${number.format(value)}${status?.status === "stale" ? " · Stale" : ""}`;
        node.title = [floors[key + "_basis"], status?.as_of?.slice(0, 10)].filter(Boolean).join(" · ");
        floorLevels.push({key, value, color});
      }
    }
    const hasHistory = Object.keys(intervals).some(key => historyBounds(key));
    for (const button of intervalButtons) {
      const key = button.dataset.interval;
      button.disabled = key === "auto" ? !hasHistory : !historyBounds(key);
    }
    if (intervalChoice !== "auto" && !historyBounds(intervalChoice)) intervalChoice = "auto";
    for (const button of rangeButtons) button.disabled = !hasHistory;
    selectRange(range);
  };
})();
