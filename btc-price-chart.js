(() => {
  const panel = document.getElementById("btc-chart");
  const surface = document.getElementById("btc-chart-interaction");
  const axes = document.getElementById("btc-chart-axes");
  const line = document.getElementById("btc-chart-line");
  const area = document.getElementById("btc-chart-area");
  const guide = document.getElementById("btc-chart-guide");
  const reading = document.getElementById("btc-chart-reading");
  const source = document.getElementById("btc-chart-source");
  const rangeButtons = [...panel.querySelectorAll("[data-days]")];
  const zoomButtons = [...panel.querySelectorAll("[data-chart-zoom]")];
  const reset = panel.querySelector("[data-chart-reset]");

  const day = 86400;
  const resolutions = {
    1: ["15m", 15 * 60], 7: ["15m", 15 * 60],
    30: ["4h", 4 * 3600], 90: ["4h", 4 * 3600], 365: ["1d", day],
  };
  const labels = {"15m": "15 min", "4h": "4 h", "1d": "1 day"};
  const plot = {left: 5, right: 410, top: 8, bottom: 182};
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
  const stamp = time => new Date(time * 1000).toISOString().slice(0, 16).replace("T", " ");

  let series = {};
  let days = 30;
  let points = [];
  let interval = 0;
  let minTime = 0;
  let maxTime = 0;
  let from = 0;
  let to = 0;
  const pointers = new Map();

  function selectRange(nextDays) {
    days = nextDays;
    const [key, seconds] = resolutions[days];
    interval = seconds;
    const item = series[key];
    points = item?.points ?? [];
    maxTime = points.at(-1)?.[0] ?? 0;
    minTime = Math.max(points[0]?.[0] ?? 0, maxTime - days * day);
    from = minTime;
    to = maxTime;
    for (const button of rangeButtons) {
      button.setAttribute("aria-pressed", String(Number(button.dataset.days) === days));
    }
    source.textContent = points.length
      ? ` · ${labels[key]} closes · ${item.stale ? "Stale · " : ""}through ${stamp(maxTime)} UTC` : "";
    draw();
  }

  function draw() {
    guide.setAttribute("visibility", "hidden");
    const span = to - from;
    zoomButtons[0].disabled = !span || span >= maxTime - minTime;
    zoomButtons[1].disabled = !span || span <= Math.min(interval * 7, maxTime - minTime);
    reset.disabled = !span || (from === minTime && to === maxTime);
    if (!span) {
      line.removeAttribute("d");
      area.removeAttribute("d");
      axes.replaceChildren();
      reading.textContent = "Data Unavailable";
      return;
    }

    const visible = points.filter(([time]) => time >= from && time <= to);
    // Include adjoining observations so the curve reaches the clipped viewport edges.
    const segment = points.filter(([time]) => time >= from - interval && time <= to + interval);
    const values = (visible.length ? visible : segment).map(([, value]) => value);
    if (!values.length) {
      line.removeAttribute("d");
      area.removeAttribute("d");
      axes.replaceChildren();
      reading.textContent = "Data Unavailable for this range";
      return;
    }

    const low = Math.min(...values);
    const high = Math.max(...values);
    const step = Math.max(1, Math.ceil(Math.max(high - low, 1) / 400) * 100);
    const yMin = Math.floor(low / step) * step - step * 0.2;
    const yMax = Math.ceil(high / step) * step + step * 0.2;
    const x = time => plot.left + (time - from) / span * width;
    const y = value => plot.bottom - (value - yMin) / (yMax - yMin) * (plot.bottom - plot.top);

    const groups = [[]];
    segment.forEach((point, index) => {
      if (index && point[0] - segment[index - 1][0] > interval * 1.5) groups.push([]);
      groups.at(-1).push([x(point[0]), y(point[1])]);
    });
    const trace = group => group.map(([px, py], i) =>
      `${i ? "L" : "M"}${px.toFixed(2)},${py.toFixed(2)}`).join("");
    const drawable = groups.filter(group => group.length);
    line.setAttribute("d", drawable.map(trace).join(""));
    area.setAttribute("d", drawable.filter(group => group.length > 1).map(group =>
      `${trace(group)}L${group.at(-1)[0]},${plot.bottom}L${group[0][0]},${plot.bottom}Z`
    ).join(""));

    const grid = [];
    for (let value = Math.ceil(yMin / step) * step; value <= yMax; value += step) {
      const row = y(value);
      grid.push(`<path d="M${plot.left} ${row}H${plot.right}" stroke="#E4E1D9"/>
        <text x="417" y="${row + 4}">$${number.format(value)}</text>`);
    }
    const format = span <= 2 * day ? hourFormat : dayFormat;
    axes.innerHTML = grid.join("") + [0, 0.33, 0.67, 1].map((fraction, index) =>
      `<text x="${plot.left + fraction * width}" y="202"
        text-anchor="${["start", "middle", "middle", "end"][index]}">${format.format((from + fraction * span) * 1000)}</text>`
    ).join("");
    const last = visible.at(-1) ?? segment.at(-1);
    reading.textContent = `${price.format(last[1])} · ${stamp(last[0])} UTC`;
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
    const nearest = points.filter(([time]) => time >= from && time <= to)
      .reduce((best, point) => !best || Math.abs(point[0] - cursor) < Math.abs(best[0] - cursor) ? point : best, null);
    if (!nearest) return;
    const x = plot.left + (nearest[0] - from) / (to - from) * width;
    for (const key of ["x1", "x2"]) guide.setAttribute(key, x);
    guide.setAttribute("y1", plot.top);
    guide.setAttribute("y2", plot.bottom);
    guide.setAttribute("visibility", "visible");
    reading.textContent = `${price.format(nearest[1])} · ${stamp(nearest[0])} UTC`;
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
    button.addEventListener("click", () => selectRange(Number(button.dataset.days)));
  }
  for (const button of zoomButtons) {
    button.addEventListener("click", () => zoom(button.dataset.chartZoom === "in" ? 2 / 3 : 1.5, 0.5));
  }
  reset.addEventListener("click", () => selectRange(days));
  window.renderBtcPriceChart = data => {
    series = data ?? {};
    for (const button of rangeButtons) {
      button.disabled = (series[resolutions[button.dataset.days][0]]?.points?.length ?? 0) < 2;
    }
    const fallback = rangeButtons.find(button => !button.disabled);
    if (!series[resolutions[days][0]] && fallback) days = Number(fallback.dataset.days);
    selectRange(days);
  };
})();
