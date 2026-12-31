// "Download PDF": builds the report as a PDF in the browser (jsPDF + Plotly.toImage), no server work.
// jsPDF is loaded on first use so the report page stays light.
(() => {
  const NAVY = [11, 27, 43], AMBER = [255, 176, 32], INK = [30, 36, 44], MUTED = [107, 119, 133], LINE = [222, 218, 210];
  const STATUS = {
    fail: { label: "FAIL", fg: [192, 57, 43], bg: [250, 228, 225] },
    warn: { label: "WARN", fg: [161, 98, 0], bg: [255, 240, 205] },
    pass: { label: "PASS", fg: [30, 125, 79], bg: [222, 242, 231] },
    not_logged: { label: "NOT CHECKED", fg: MUTED, bg: [235, 235, 232] },
    unavailable: { label: "NOT AVAILABLE", fg: MUTED, bg: [235, 235, 232] },
    error: { label: "ERROR", fg: MUTED, bg: [235, 235, 232] },
  };
  const SRC = { log_param: "from the log", ardupilot_docs: "ArduPilot docs", px4_flight_review: "PX4 Flight Review",
    defy_starting_value: "Defy starting value" };
  const LINE_COLORS = ["#0b1b2b", "#ffb020", "#2a7ab0", "#1e7d4f", "#8e44ad", "#c0392b", "#7f8c8d", "#d35400"];
  const PAGE_W = 210, PAGE_H = 297, M = 16, W = PAGE_W - 2 * M, BOTTOM = PAGE_H - 18;

  let libPromise = null;
  function loadLib() {
    if (window.jspdf) return Promise.resolve();
    libPromise = libPromise || new Promise((ok, bad) => {
      const s = document.createElement("script");
      s.src = "/static/jspdf.umd.min.js"; s.onload = ok; s.onerror = () => bad(new Error("could not load jsPDF"));
      document.head.append(s);
    });
    return libPromise;
  }

  // The built-in PDF fonts cover Latin-1 only.
  const SUBS = { "–": "-", "—": "-", "…": "...", "‘": "'", "’": "'", "“": '"', "”": '"',
    "≥": ">=", "≤": "<=", "→": "->", "›": ">" };
  const latin = (t) => String(t ?? "").replace(/[^\x00-\xff]/g, (c) => SUBS[c] || "?");
  const mmss = (s) => { s = Math.round(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const num = (v) => (typeof v === "number" ? (Math.abs(v) >= 100 ? Math.round(v) : Math.round(v * 100) / 100) : v ?? "-");

  async function chartImage(data, duration) {
    const traces = data.lines.map((l, i) => ({ x: l.t, y: l.y, name: l.name, type: "scatter", mode: "lines",
      line: { width: 1.6, color: LINE_COLORS[i % LINE_COLORS.length] } }));
    const shapes = data.windows.map(([s, e, sev]) => ({ type: "rect", xref: "x", yref: "paper", x0: s,
      x1: Math.max(e, s + 0.5), y0: 0, y1: 1, line: { width: 0 },
      fillcolor: sev === "fail" ? "rgba(192,57,43,.15)" : "rgba(255,176,32,.25)" }));
    return Plotly.toImage({ data: traces, layout: {
      width: 1100, height: 360, margin: { l: 56, r: 16, t: 10, b: 70 }, shapes, showlegend: true,
      legend: { orientation: "h", y: -0.28 }, paper_bgcolor: "#fff", plot_bgcolor: "#fff", font: { size: 14 },
      xaxis: { title: { text: "seconds from log start" }, range: [0, duration], zeroline: false, gridcolor: "#eee" },
      yaxis: { zeroline: false, gridcolor: "#eee" } } }, { format: "png", width: 1100, height: 360 });
  }

  async function build(r, reportId) {
    await loadLib();
    const { jsPDF } = window.jspdf;
    const doc = new jsPDF({ unit: "mm", format: "a4", compress: true });
    let y = 0;
    const s = r.summary;

    const font = (size, style = "normal", color = INK) => { doc.setFont("helvetica", style); doc.setFontSize(size); doc.setTextColor(...color); };
    const need = (h) => { if (y + h > BOTTOM) { doc.addPage(); y = M; } };
    const para = (text, size, style, color, x = M, width = W, lead = 1.35) => {
      font(size, style, color);
      const lines = doc.splitTextToSize(latin(text), width);
      const h = lines.length * size * 0.3528 * lead;
      need(h);
      doc.text(lines, x, y + size * 0.3528, { lineHeightFactor: lead });
      y += h;
    };
    const pill = (status, x, yy, size = 8) => {
      const st = STATUS[status] || STATUS.not_logged;
      font(size, "bold", st.fg);
      const w = doc.getTextWidth(st.label) + 5;
      doc.setFillColor(...st.bg); doc.roundedRect(x, yy, w, size * 0.3528 + 3, 1.6, 1.6, "F");
      doc.text(st.label, x + 2.5, yy + size * 0.3528 + 0.9);
      return w;
    };

    // Header band
    doc.setFillColor(...NAVY); doc.rect(0, 0, PAGE_W, 18, "F");
    doc.setFillColor(...AMBER); doc.rect(M, 7, 7, 4, "F");
    font(13, "bold", [255, 255, 255]); doc.text("DEFY", M + 10, 11);
    font(9, "normal", [205, 214, 224]); doc.text("Flight log report", M + 27, 11);
    y = 28;

    // Title + overall
    font(18, "bold"); doc.text(latin(`${s.vehicle} ${s.firmware}`.trim()), M, y);
    const notRun = r.checks.filter((c) => c.status === "not_logged").length;
    const st = STATUS[r.overall] || STATUS.not_logged;
    const missing = r.checks.some((c) => c.unavailable);
    const overall = `OVERALL: ${st.label}` + (missing ? ` (${r.checks.length - notRun} OF ${r.checks.length} CHECKS)` : r.overall === "pass" && notRun ? ` (${notRun} NOT RUN)` : "");
    font(9, "bold", st.fg);
    const ow = doc.getTextWidth(overall) + 8;
    doc.setFillColor(...st.bg); doc.roundedRect(PAGE_W - M - ow, y - 6, ow, 8, 2, 2, "F");
    doc.text(overall, PAGE_W - M - ow + 4, y - 0.8);
    y += 5;
    const when = s.start_utc ? new Date(s.start_utc).toUTCString().replace(" GMT", " UTC") : "date not logged";
    para(`${r.file_name} · flown ${when}`, 9, "normal", MUTED);
    y += 3;

    // Notes
    r.notes.forEach((n) => {
      font(9, "normal");
      const lines = doc.splitTextToSize(latin(n), W - 8);
      const h = lines.length * 9 * 0.3528 * 1.35 + 5;
      need(h);
      doc.setFillColor(255, 240, 205); doc.roundedRect(M, y, W, h, 2, 2, "F");
      font(9, "normal", [161, 98, 0]); doc.text(lines, M + 4, y + 3 + 9 * 0.3528, { lineHeightFactor: 1.35 });
      y += h + 3;
    });

    // Stats grid (3 x 2)
    const stats = [
      ["LOG LENGTH", mmss(s.duration_s)], [s.autopilot === "DJI" ? "MOTORS ON" : "ARMED", mmss(s.armed_s)],
      ["MAX ALTITUDE", s.max_alt_m != null ? `${s.max_alt_m} m` : "-"],
      ["DISTANCE", s.distance_m != null ? `${Math.round(s.distance_m)} m` : "-"],
      ["MAX SPEED", s.max_speed_ms != null ? `${s.max_speed_ms} m/s` : "-"],
      ["BATTERY USED", s.battery_used_mah != null ? `${Math.round(s.battery_used_mah)} mAh` : "-"],
    ];
    need(30);
    const cw = W / 3, ch = 13;
    stats.forEach(([k, v], i) => {
      const x = M + (i % 3) * cw, yy = y + Math.floor(i / 3) * ch;
      doc.setDrawColor(...LINE); doc.rect(x, yy, cw, ch);
      font(7, "normal", MUTED); doc.text(k, x + 3, yy + 4.5);
      font(11, "bold"); doc.text(latin(v), x + 3, yy + 10.2);
    });
    y += 2 * ch + 8;

    // Checks
    font(10, "bold", MUTED); need(10); doc.text("HEALTH CHECKS", M, y); y += 5;
    for (const c of r.checks) {
      need(22);
      doc.setDrawColor(...LINE); doc.line(M, y, M + W, y); y += 4;
      const pw = pill(c.unavailable ? "unavailable" : c.status, M, y);
      font(11, "bold", c.unavailable ? MUTED : INK); doc.text(latin(c.title), M + pw + 4, y + 4.2);
      y += 8;
      para(c.finding, 9.5, "normal", c.unavailable ? MUTED : INK);
      const bits = Object.entries(c.metrics || {}).map(([k, [v, u]]) => `${k.replace(/_/g, " ")}: ${num(v)} ${u}`.trim());
      Object.entries(c.thresholds_used || {}).forEach(([k, t]) => {
        if (t.value != null) bits.push(`${k.replace(/_/g, " ")} limit: ${num(t.value)} ${t.unit} (${t.param ? `from ${t.param}` : SRC[t.source] || t.source})`);
      });
      if (bits.length) { y += 1; para(bits.join("   ·   "), 8, "normal", MUTED); }
      if (c.signals && c.signals.length) {
        try {
          const res = await fetch(`/api/reports/${reportId}/signals/${c.id}`);
          if (res.ok) {
            const img = await chartImage(await res.json(), s.duration_s);
            const h = W * 360 / 1100;
            need(h + 2); y += 2;
            doc.addImage(img, "PNG", M, y, W, h, undefined, "FAST"); y += h;
          }
        } catch (e) { /* a chart that fails to render shouldn't stop the PDF */ }
      }
      if (c.windows.length) {
        y += 1;
        const ws = c.windows.slice(0, 8).map((w) => `${mmss(w.start_s)}-${mmss(w.end_s)}  ${w.severity}  ${w.note || ""}`);
        if (c.windows.length > 8) ws.push(`...and ${c.windows.length - 8} more`);
        para(ws.join("\n"), 8, "normal", MUTED);
      }
      y += 4;
    }

    // Events table
    need(20); y += 2;
    font(10, "bold", MUTED); doc.text("EVENTS", M, y); y += 5;
    const SEV = { fail: STATUS.fail.fg, warn: STATUS.warn.fg, info: INK };
    const maxRows = 400;
    r.events.slice(0, maxRows).forEach((e) => {
      font(8.5, "normal");
      const lines = doc.splitTextToSize(latin(e.text), W - 40);
      const h = lines.length * 8.5 * 0.3528 * 1.3 + 1.5;
      need(h);
      font(8.5, "normal", MUTED); doc.text(mmss(e.t), M, y + 3); doc.text(e.kind, M + 13, y + 3);
      font(8.5, e.severity === "info" ? "normal" : "bold", SEV[e.severity] || INK);
      doc.text(lines, M + 40, y + 3, { lineHeightFactor: 1.3 });
      y += h;
    });
    if (r.events.length > maxRows) para(`...and ${r.events.length - maxRows} more events (see the web report)`, 8.5, "italic", MUTED);
    if (!r.events.length) para("No events logged.", 9, "normal", MUTED);

    // Footer on every page
    const pages = doc.getNumberOfPages();
    for (let i = 1; i <= pages; i++) {
      doc.setPage(i);
      doc.setDrawColor(...LINE); doc.line(M, PAGE_H - 12, PAGE_W - M, PAGE_H - 12);
      font(7, "normal", MUTED);
      doc.text(latin(`Defy flight log analyzer · report ${reportId} · engine v${r.engine_version} · ` +
        "A screening aid, not an airworthiness inspection."), M, PAGE_H - 8);
      doc.text(`${i} / ${pages}`, PAGE_W - M, PAGE_H - 8, { align: "right" });
    }
    const base = String(r.file_name || "report").replace(/\.[^.]+$/, "").replace(/[^\w.-]+/g, "_");
    doc.save(`defy-report-${base}.pdf`);
  }

  window.DefyPDF = { build };
})();
