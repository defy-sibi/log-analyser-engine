(() => {
  const id = document.body.dataset.reportId;
  const INVOICE_KEY = `invoice:${id}`;
  const $ = (s) => document.getElementById(s);
  const LABEL = { fail: "Fail", warn: "Warn", pass: "Pass", not_logged: "Not checked", error: "Error" };
  const STAGE = { queued: "Waiting for a free slot", parsing: "Reading the log", analysing: "Running the checks", done: "Done" };
  const COLORS = { fail: "#c0392b", warn: "#ffb020", info: "#6b7785" };
  const LINE_COLORS = ["#0b1b2b", "#ffb020", "#2a7ab0", "#1e7d4f", "#8e44ad", "#c0392b", "#7f8c8d", "#d35400"];

  const el = (tag, props = {}, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v);
    }
    kids.forEach((k) => k && n.append(k));
    return n;
  };
  const { reading, limit, clock: mmss } = window.DefyFormat;

  async function poll() {
    try {
      const res = await fetch(`/api/reports/${id}/status`);
      const s = await res.json();
      if (!res.ok) return fail(s.error ? s.error.message : "Report not found.");
      $("p-bar").style.width = `${s.progress}%`;
      $("p-stage").textContent = `${STAGE[s.status] || s.status} · ${s.progress}%`;
      if (s.status === "failed") return fail(s.error ? s.error.message : "Analysis failed.");
      if (s.status === "done") return load();
    } catch (e) { /* transient network error: keep polling */ }
    setTimeout(poll, 1000);
  }

  function fail(msg) {
    $("p-title").textContent = "We couldn't analyse this log";
    $("p-error").textContent = msg; $("p-error").hidden = false; $("p-again").hidden = false;
    $("p-bar").parentElement.hidden = true; $("p-stage").hidden = true;
  }

  async function load() {
    const res = await fetch(`/api/reports/${id}`);
    const r = await res.json();
    if (!res.ok) return fail(r.error ? r.error.message : "Report not available.");
    $("progress").hidden = true;
    if (r.locked) return showLocked(r);
    $("result").hidden = false;
    render(r);
  }

  const PAYMENT_MSG = {
    unpaid: "The payment wasn't completed, so you haven't been charged.",
    declined: "That payment didn't go through. Try again, or pay another way.",
    pending: "Your payment is still being processed. Reload this page in a few minutes.",
    unknown: "We couldn't confirm your payment yet. Reload this page in a minute before paying again.",
  };

  function showLocked(r) {
    const pay = $("l-pay"), msg = $("l-msg");
    const say = (text) => { msg.textContent = text; msg.hidden = !text; };
    document.title = `${r.file_name} · Defy flight report`;
    $("locked").hidden = false;
    $("l-overall").classList.add(r.overall); $("l-overall").textContent = `Overall: ${LABEL[r.overall]}`;
    const ran = r.checks_ran;
    if (ran.length < r.checks_total) {
      $("l-overall").textContent += ` (${ran.length} of ${r.checks_total} checks)`;
      $("l-covers").textContent = ran.length
        ? `${ran.length} of ${r.checks_total} checks ran on this log: ${ran.join(", ")}. Unlock the report to see what ` +
          `${ran.length > 1 ? "they" : "it"} found, the charts, the event timeline, the PDF and, if the log has GPS, the flight map.`
        : `None of the ${r.checks_total} checks could run on this log. The report only has the flight summary and the event timeline.`;
      const item = (title, text) => $("l-missing").append(el("li", {}, el("b", { text: title }), ` ${text}`));
      r.checks_not_run.forEach((c) => item(`${c.title} not checked:`, `${c.reason}.`));
      if (r.checks_unavailable.length) item(`Not available for ${r.autopilot} logs:`, `${r.checks_unavailable.join(", ")}.`);
      $("l-missing").hidden = false;
    }
    $("l-file").textContent = r.file_name;
    const label = `Unlock full report · ${r.total}`;
    if (r.states) {
      Object.entries(r.states).sort((a, b) => a[1].localeCompare(b[1]))
        .forEach(([code, name]) => $("b-state").append(el("option", { value: code, text: name })));
      $("l-buyer").hidden = false;
    }
    $("l-terms").hidden = !r.policies;
    pay.textContent = label;
    $("l-note").textContent = `${r.price}. One payment for this report, by ${r.pay_methods}, on ${r.pay_on}'s secure page. ` +
      "Anyone you share the link with can then open it.";
    const outcome = new URLSearchParams(window.location.search).get("payment");
    if (r.payment_pending) { $("l-form").hidden = true; $("l-terms").hidden = true; say(outcome === "unknown" ? PAYMENT_MSG.unknown : PAYMENT_MSG.pending); }
    else if (Object.hasOwn(PAYMENT_MSG, outcome || "") && outcome !== "pending") say(PAYMENT_MSG[outcome]);
    $("l-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      pay.disabled = true; pay.textContent = `Opening ${r.pay_on}…`; say("");
      try {
        const res = await fetch(`/api/reports/${id}/checkout`, { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ state: $("b-state").value, name: $("b-name").value, gstin: $("b-gstin").value,
            address: $("b-address").value }) });
        const d = await res.json();
        if (res.ok) {
          // Only the buyer's browser learns this link: the report itself is often shared.
          try { if (d.invoice) localStorage.setItem(INVOICE_KEY, d.invoice); } catch (e) { /* storage is blocked */ }
          window.location.href = d.url; return;
        }
        say(d.error ? d.error.message : "Couldn't start the payment. Try again.");
      } catch (e) { say("Couldn't start the payment. Check your connection and try again."); }
      pay.disabled = false; pay.textContent = label;
    });
    // Coming back from the payment page with the browser's Back button can restore this page mid-click.
    window.addEventListener("pageshow", (e) => { if (e.persisted) window.location.reload(); });
  }

  function invoiceLink() {
    let url = null;
    try { url = localStorage.getItem(INVOICE_KEY); } catch (e) { /* storage is blocked */ }
    if (url) { $("r-invoice").href = url; $("r-invoice").hidden = false; }
  }

  function render(r) {
    invoiceLink();
    const s = r.summary;
    document.title = `${r.file_name} · Defy flight report`;
    $("r-title").textContent = `${s.vehicle} ${s.firmware}`.trim();
    const when = s.start_utc ? new Date(s.start_utc).toUTCString().replace(" GMT", " UTC") : "date not logged";
    $("r-sub").textContent = `${r.file_name} · flown ${when}`;
    const notRun = r.checks.filter((c) => c.status === "not_logged").length;
    const ov = $("r-overall"); ov.classList.add(r.overall);
    const missing = r.checks.filter((c) => c.unavailable).length;
    ov.textContent = `Overall: ${LABEL[r.overall]}` + (missing ? ` (${r.checks.length - notRun} of ${r.checks.length} checks)`
      : r.overall === "pass" && notRun ? ` (${notRun} not run)` : "");
    const pdf = $("r-pdf");
    pdf.addEventListener("click", async () => {
      pdf.disabled = true; pdf.textContent = "Preparing PDF…";
      try { await window.DefyPDF.build(r, id); pdf.textContent = "Download PDF"; }
      catch (e) { pdf.textContent = "PDF failed, try again"; }
      pdf.disabled = false;
    });
    r.notes.forEach((n) => $("r-notes").append(el("div", { class: "banner", text: n })));

    const stats = [
      ["Log length", mmss(s.duration_s)], [s.autopilot === "DJI" ? "Motors on" : "Armed", mmss(s.armed_s)],
      ["Max altitude", reading(s.max_alt_m, "m")],
      ["Distance", s.distance_m != null ? `${Math.round(s.distance_m)} m` : "—"],
      ["Max speed", reading(s.max_speed_ms, "m/s")],
      ["Battery used", s.battery_used_mah != null ? `${Math.round(s.battery_used_mah)} mAh` : "—"],
    ];
    stats.forEach(([k, v]) => $("r-stats").append(el("div", { class: "stat" }, el("small", { text: k }), el("b", { text: v }))));

    r.checks.filter((c) => !c.unavailable).forEach((c) => $("r-checks").append(checkCard(c, r)));
    if (missing) {
      $("r-checks").append(el("p", { class: "unavailable-head", text: `Not available for ${s.autopilot} logs` }));
      r.checks.filter((c) => c.unavailable).forEach((c) => $("r-checks").append(unavailableCard(c)));
    }
    timeline(r.events, s.duration_s);
    flightMap(r).catch(() => { $("r-mapsec").hidden = true; });
    const exp = r.expires_at ? new Date(r.expires_at).toUTCString().slice(0, 16) : "never";
    $("r-footer").textContent = `Engine v${r.engine_version} · thresholds ${r.thresholds_version} · ` +
      `report expires ${exp} · A screening aid, not an airworthiness inspection.`;
  }

  // Nothing to open: the log never has this data, so the card only says why.
  function unavailableCard(c) {
    return el("article", { class: "check unavailable" }, el("div", { class: "row" },
      el("span", { class: "pill", text: "Not available" }),
      el("div", {}, el("div", { class: "title", text: c.title }), el("div", { class: "finding", text: c.finding }))));
  }

  function checkCard(c, r) {
    const card = el("article", { class: `check ${c.status}` });
    const head = el("button", { "aria-expanded": "false" },
      el("span", { class: `pill ${c.status}`, text: LABEL[c.status] }),
      el("div", {}, el("div", { class: "title", text: c.title }), el("div", { class: "finding", text: c.finding })),
      el("span", { class: "chev", text: "›", "aria-hidden": "true" }));
    const detail = el("div", { class: "detail" }); detail.hidden = true;
    card.append(head, detail);
    let loaded = false;
    head.addEventListener("click", async () => {
      const open = detail.hidden;
      detail.hidden = !open; card.classList.toggle("open", open); head.setAttribute("aria-expanded", String(open));
      if (open && !loaded) { loaded = true; await fillDetail(detail, c, r); }
    });
    return card;
  }

  async function fillDetail(detail, c, r) {
    const m = el("div", { class: "metrics" });
    Object.entries(c.metrics || {}).forEach(([k, [v, unit]]) =>
      m.append(el("span", {}, `${k.replace(/_/g, " ")}: `, el("b", { text: reading(v, unit, k) }))));
    Object.entries(c.thresholds_used || {}).forEach(([k, t]) => {
      if (t.value == null) return;
      const src = t.source === "log_param" ? `from ${t.param}` : t.source === "ardupilot_docs" ? "ArduPilot docs" : t.source === "px4_flight_review" ? "PX4 Flight Review" : "Defy starting value";
      m.append(el("span", {}, `${k.replace(/_/g, " ")} limit: `, el("b", { text: `${limit(t.value)} ${t.unit}` }), ` (${src})`));
    });
    detail.append(m);
    if (c.signals && c.signals.length) {
      const plot = el("div", { class: "plot" }); detail.append(plot);
      const res = await fetch(`/api/reports/${id}/signals/${c.id}`);
      if (res.ok) drawSignals(plot, await res.json(), r.summary.duration_s);
      else plot.replaceWith(el("p", { class: "small", text: "No plot data for this check." }));
    } else if (!c.windows.length) {
      detail.append(el("p", { class: "small", text: "Nothing to plot for this check." }));
    }
    if (c.windows.length) {
      const list = el("ul", { class: "small" });
      c.windows.slice(0, 12).forEach((w) => list.append(el("li", { text: `${mmss(w.start_s)}–${mmss(w.end_s)} · ${w.severity} · ${w.note || ""}` })));
      if (c.windows.length > 12) list.append(el("li", { text: `…and ${c.windows.length - 12} more` }));
      detail.append(list);
    }
    if (r.feedback_enabled) detail.append(feedback(c));
  }

  function drawSignals(node, data, duration) {
    const traces = data.lines.map((l, i) => ({ x: l.t, y: l.y, name: l.name, type: "scatter", mode: "lines",
      line: { width: 1.4, color: LINE_COLORS[i % LINE_COLORS.length] } }));
    const shapes = data.windows.map(([s, e, sev]) => ({ type: "rect", xref: "x", yref: "paper", x0: s, x1: Math.max(e, s + 0.5),
      y0: 0, y1: 1, fillcolor: sev === "fail" ? "rgba(192,57,43,.15)" : "rgba(255,176,32,.22)", line: { width: 0 } }));
    Plotly.newPlot(node, traces, {
      margin: { l: 44, r: 12, t: 8, b: 36 }, shapes, showlegend: true, legend: { orientation: "h", y: -0.2 },
      xaxis: { title: { text: "seconds from log start" }, range: [0, duration], zeroline: false },
      yaxis: { zeroline: false }, paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "#fff", font: { size: 11 },
    }, { displayModeBar: false, responsive: true });
  }

  // ---- Flight map: the armed GPS track, with problem stretches and events placed on it by time.
  const MAP_COLORS = { path: "#00e5ff", halo: "#0b1b2b", warn: "#ffb020", fail: "#ff3b30",
    takeoff: "#2ecc71", landing: "#3498db", info: "#ffffff" };

  function posAt(tr, t) {
    const n = tr.t.length;
    if (t < tr.t[0] - 5 || t > tr.t[n - 1] + 5) return null;  // outside the armed track
    if (t <= tr.t[0]) return [tr.lat[0], tr.lon[0]];
    if (t >= tr.t[n - 1]) return [tr.lat[n - 1], tr.lon[n - 1]];
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (tr.t[mid] <= t) lo = mid; else hi = mid; }
    const f = (t - tr.t[lo]) / ((tr.t[hi] - tr.t[lo]) || 1);
    return [tr.lat[lo] + f * (tr.lat[hi] - tr.lat[lo]), tr.lon[lo] + f * (tr.lon[hi] - tr.lon[lo])];
  }

  function fitView(tr, node) {
    const lats = tr.lat, lons = tr.lon;
    const minLat = Math.min(...lats), maxLat = Math.max(...lats), minLon = Math.min(...lons), maxLon = Math.max(...lons);
    const merc = (d) => Math.log(Math.tan(Math.PI / 4 + (d * Math.PI) / 360));
    const w = node.clientWidth || 800, h = node.clientHeight || 420;
    const lonSpan = Math.max((maxLon - minLon) * 1.25, 1e-6);
    const ySpan = Math.max((merc(maxLat) - merc(minLat)) * 1.25, 1e-8);
    // MapLibre zoom levels are based on 512 px tiles.
    const zoom = Math.min(Math.log2((w / 512) * (360 / lonSpan)), Math.log2((h / 512) * ((2 * Math.PI) / ySpan)), 20);
    return { center: { lat: (minLat + maxLat) / 2, lon: (minLon + maxLon) / 2 }, zoom: Math.max(zoom, 1) };
  }

  function mapStyle() {
    const d = document.body.dataset;
    const layers = [{ id: "bg", type: "background", paint: { "background-color": "#1b2733" } }];
    const sources = {};
    if (d.mapTiles) {
      sources.base = { type: "raster", tiles: [d.mapTiles], tileSize: 256, maxzoom: Number(d.mapMaxZoom) || 18,
        attribution: d.mapAttribution || "" };
      layers.push({ id: "base", type: "raster", source: "base" });
    }
    return { version: 8, sources, layers };
  }

  async function flightMap(r) {
    const res = await fetch(`/api/reports/${id}/signals/map`);
    if (!res.ok) return;  // no GPS fix while armed: no map section
    const tr = (await res.json()).track;
    if (!tr || tr.t.length < 2) return;
    $("r-mapsec").hidden = false;
    const node = $("r-map");
    const hoverPath = tr.t.map((t) => `${mmss(t)}`);
    const traces = [
      { type: "scattermap", mode: "lines", lat: tr.lat, lon: tr.lon, line: { width: 6, color: MAP_COLORS.halo },
        hoverinfo: "skip", showlegend: false },
      { type: "scattermap", mode: "lines", lat: tr.lat, lon: tr.lon, line: { width: 3, color: MAP_COLORS.path },
        text: hoverPath, hovertemplate: "%{text}<extra>Flight path</extra>", showlegend: false },
    ];

    // Problem spots: each warn/fail window of each check, drawn over the path.
    const spots = [];
    r.checks.forEach((c) => c.windows.forEach((w) => {
      if (w.severity !== "warn" && w.severity !== "fail") return;
      const a = posAt(tr, w.start_s), b = posAt(tr, Math.max(w.end_s, w.start_s + 0.5));
      if (!a || !b) return;
      const lat = [a[0]], lon = [a[1]];
      tr.t.forEach((t, i) => { if (t > w.start_s && t < w.end_s) { lat.push(tr.lat[i]); lon.push(tr.lon[i]); } });
      lat.push(b[0]); lon.push(b[1]);
      spots.push({ c, w, lat, lon });
    }));
    ["warn", "fail"].forEach((sev) => {
      const mine = spots.filter((p) => p.w.severity === sev);
      if (!mine.length) return;
      const lat = [], lon = [], text = [];
      mine.forEach((p) => {
        const label = `${p.c.title} · ${LABEL[sev]} · ${mmss(p.w.start_s)}–${mmss(p.w.end_s)}${p.w.note ? ` · ${p.w.note}` : ""}`;
        p.lat.forEach((v, i) => { lat.push(v); lon.push(p.lon[i]); text.push(label); });
        lat.push(null); lon.push(null); text.push(null);
      });
      traces.push({ type: "scattermap", mode: "lines", lat, lon, text, connectgaps: false,
        line: { width: 6, color: MAP_COLORS[sev] }, hovertemplate: "%{text}<extra></extra>", showlegend: false });
    });

    // Markers: takeoff, landing, then failsafes, errors, mode changes and other warn/fail events.
    const pts = [
      { lat: tr.lat[0], lon: tr.lon[0], color: MAP_COLORS.takeoff, size: 13, text: `Takeoff / armed · ${mmss(tr.t[0])}` },
      { lat: tr.lat[tr.lat.length - 1], lon: tr.lon[tr.lon.length - 1], color: MAP_COLORS.landing, size: 13,
        text: `Landing / disarmed · ${mmss(tr.t[tr.t.length - 1])}` },
    ];
    r.events.forEach((e) => {
      const keep = e.kind === "failsafe" || e.kind === "error" || e.kind === "mode" || e.severity !== "info";
      if (!keep) return;
      const p = posAt(tr, e.t);
      if (!p) return;
      const color = e.severity === "fail" ? MAP_COLORS.fail : e.severity === "warn" ? MAP_COLORS.warn : MAP_COLORS.info;
      pts.push({ lat: p[0], lon: p[1], color, size: e.kind === "mode" ? 8 : 11, text: `${mmss(e.t)} · ${e.text}` });
    });
    traces.push({ type: "scattermap", mode: "markers", lat: pts.map((p) => p.lat), lon: pts.map((p) => p.lon),
      text: pts.map((p) => p.text), hovertemplate: "%{text}<extra></extra>", showlegend: false,
      marker: { size: pts.map((p) => p.size), color: pts.map((p) => p.color), opacity: 0.95 } });

    Plotly.newPlot(node, traces, {
      margin: { l: 0, r: 0, t: 0, b: 0 }, paper_bgcolor: "rgba(0,0,0,0)", hovermode: "closest",
      map: { style: mapStyle(), ...fitView(tr, node) },
    }, { displayModeBar: false, responsive: true, scrollZoom: true });

    const key = (cls, color, label) => el("span", { class: "key" }, el("i", { class: cls, style: `background:${color}` }), label);
    const legend = $("r-maplegend");
    legend.append(key("sw", MAP_COLORS.path, "Flight path"), key("dot", MAP_COLORS.takeoff, "Takeoff"),
      key("dot", MAP_COLORS.landing, "Landing"));
    if (spots.some((p) => p.w.severity === "warn")) legend.append(key("sw", MAP_COLORS.warn, "Warning stretch"));
    if (spots.some((p) => p.w.severity === "fail")) legend.append(key("sw", MAP_COLORS.fail, "Failure stretch"));
    if (pts.length > 2) legend.append(key("dot", MAP_COLORS.info, "Event (hover for details)"));
    const d = document.body.dataset;
    $("r-mapcredit").textContent = d.mapTiles ? (d.mapAttribution || "") : "No map background configured";
  }

  function feedback(c) {
    const box = el("div", { class: "fb" }, el("span", { text: "Was this check right?" }));
    ["helpful", "wrong"].forEach((verdict) => {
      const b = el("button", { type: "button", text: verdict === "helpful" ? "Yes" : "No, it's wrong" });
      b.addEventListener("click", async () => {
        const res = await fetch(`/api/reports/${id}/feedback`, { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ check_id: c.id, verdict }) });
        box.textContent = res.ok ? "Thanks, noted." : "Couldn't save feedback.";
      });
      box.append(b);
    });
    return box;
  }

  function timeline(events, duration) {
    const rows = { failsafe: "Failsafes", error: "Errors", mode: "Modes", event: "Events", message: "Messages" };
    const kinds = Object.keys(rows).filter((k) => events.some((e) => e.kind === k));
    const traces = kinds.map((k) => {
      const ev = events.filter((e) => e.kind === k);
      return { x: ev.map((e) => e.t), y: ev.map(() => rows[k]), text: ev.map((e) => `${mmss(e.t)} · ${e.text}`),
        hoverinfo: "text", mode: "markers", type: "scatter", name: rows[k], showlegend: false,
        marker: { size: 10, symbol: k === "mode" ? "diamond" : "circle", color: ev.map((e) => COLORS[e.severity] || COLORS.info) } };
    });
    Plotly.newPlot($("r-timeline"), traces, {
      margin: { l: 80, r: 12, t: 8, b: 36 }, xaxis: { range: [0, duration], title: { text: "seconds from log start" } },
      yaxis: { categoryorder: "array", categoryarray: kinds.map((k) => rows[k]).reverse() },
      paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "#fff", font: { size: 11 },
    }, { displayModeBar: false, responsive: true });
    const body = $("r-events");
    events.forEach((e) => body.append(el("tr", { class: e.severity },
      el("td", { class: "t", text: mmss(e.t) }), el("td", { text: e.kind }), el("td", { text: e.text }))));
  }

  poll();
})();
