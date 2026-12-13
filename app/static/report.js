(() => {
  const id = document.body.dataset.reportId;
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
  const mmss = (s) => { s = Math.round(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const fmtNum = (v) => (typeof v === "number" ? (Math.abs(v) >= 100 ? Math.round(v) : Math.round(v * 100) / 100) : v);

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
    $("progress").hidden = true; $("result").hidden = false;
    render(r);
  }

  function render(r) {
    const s = r.summary;
    document.title = `${r.file_name} · Defy flight report`;
    $("r-title").textContent = `${s.vehicle} ${s.firmware}`;
    const when = s.start_utc ? new Date(s.start_utc).toUTCString().replace(" GMT", " UTC") : "date not logged";
    $("r-sub").textContent = `${r.file_name} · flown ${when}`;
    const notRun = r.checks.filter((c) => c.status === "not_logged").length;
    const ov = $("r-overall"); ov.classList.add(r.overall);
    ov.textContent = `Overall: ${LABEL[r.overall]}` + (r.overall === "pass" && notRun ? ` (${notRun} not run)` : "");
    const pdf = $("r-pdf");
    pdf.addEventListener("click", async () => {
      pdf.disabled = true; pdf.textContent = "Preparing PDF…";
      try { await window.DefyPDF.build(r, id); pdf.textContent = "Download PDF"; }
      catch (e) { pdf.textContent = "PDF failed, try again"; }
      pdf.disabled = false;
    });
    r.notes.forEach((n) => $("r-notes").append(el("div", { class: "banner", text: n })));

    const stats = [
      ["Log length", mmss(s.duration_s)], ["Armed", mmss(s.armed_s)],
      ["Max altitude", s.max_alt_m != null ? `${s.max_alt_m} m` : "—"],
      ["Distance", s.distance_m != null ? `${Math.round(s.distance_m)} m` : "—"],
      ["Max speed", s.max_speed_ms != null ? `${s.max_speed_ms} m/s` : "—"],
      ["Battery used", s.battery_used_mah != null ? `${Math.round(s.battery_used_mah)} mAh` : "—"],
    ];
    stats.forEach(([k, v]) => $("r-stats").append(el("div", { class: "stat" }, el("small", { text: k }), el("b", { text: v }))));

    r.checks.forEach((c) => $("r-checks").append(checkCard(c, r)));
    timeline(r.events, s.duration_s);
    const exp = r.expires_at ? new Date(r.expires_at).toUTCString().slice(0, 16) : "never";
    $("r-footer").textContent = `Engine v${r.engine_version} · thresholds ${r.thresholds_version} · ` +
      `report expires ${exp} · A screening aid, not an airworthiness inspection.`;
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
      m.append(el("span", {}, `${k.replace(/_/g, " ")}: `, el("b", { text: `${fmtNum(v)} ${unit}`.trim() }))));
    Object.entries(c.thresholds_used || {}).forEach(([k, t]) => {
      if (t.value == null) return;
      const src = t.source === "log_param" ? `from ${t.param}` : t.source === "ardupilot_docs" ? "ArduPilot docs" : t.source === "px4_flight_review" ? "PX4 Flight Review" : "Defy starting value";
      m.append(el("span", {}, `${k.replace(/_/g, " ")} limit: `, el("b", { text: `${fmtNum(t.value)} ${t.unit}` }), ` (${src})`));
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
