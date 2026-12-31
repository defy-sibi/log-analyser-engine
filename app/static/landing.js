(() => {
  const form = document.getElementById("upload");
  const drop = document.getElementById("drop");
  const input = document.getElementById("file");
  const err = document.getElementById("err");
  const label = drop.querySelector("strong");
  const up = document.getElementById("up");
  const bar = document.getElementById("up-bar");
  const meter = bar.parentElement;
  const text = document.getElementById("up-text");
  const cancel = document.getElementById("up-cancel");
  const maxMb = Number(form.dataset.maxMb) || 100;
  const dji = form.dataset.dji === "1";
  const IDLE = label.textContent;
  let xhr = null;

  const mb = (b) => (b / 1048576).toFixed(b < 10485760 ? 1 : 0);
  const secs = (s) => (s >= 90 ? `${Math.round(s / 60)} min` : `${Math.max(1, Math.round(s))} s`);

  function reset() {
    xhr = null; up.hidden = true; drop.classList.remove("busy"); drop.removeAttribute("aria-busy");
    label.textContent = IDLE; input.value = "";
  }
  function showError(msg) { reset(); err.textContent = msg; err.hidden = false; }
  function setProgress(pct, msg) {
    bar.style.width = `${pct}%`; meter.setAttribute("aria-valuenow", String(Math.round(pct))); text.textContent = msg;
  }

  function send(file) {
    if (xhr) return;  // one upload at a time
    err.hidden = true;
    if (file.size > maxMb * 1048576) return showError(`Logs up to ${maxMb} MB are supported. This one is ${mb(file.size)} MB.`);
    if (dji && /\.dat$/i.test(file.name)) return showError("DJI .DAT files aren't supported. Choose the .txt flight record from DJI's app.");
    if (!(dji ? /\.(bin|ulg|txt)$/i : /\.(bin|ulg)$/i).test(file.name)) {
      return showError(dji ? "Choose an ArduPilot .bin, PX4 .ulg or DJI .txt log." : "Choose an ArduPilot .bin or PX4 .ulg log.");
    }

    const body = new FormData();
    body.append("file", file);
    xhr = new XMLHttpRequest();
    const started = performance.now();
    label.textContent = `Uploading ${file.name}`;
    drop.classList.add("busy"); drop.setAttribute("aria-busy", "true");
    up.hidden = false; cancel.hidden = false;
    setProgress(0, `Starting upload · ${mb(file.size)} MB`);

    xhr.upload.addEventListener("progress", (e) => {
      if (!e.lengthComputable) return;
      const pct = (e.loaded / e.total) * 100;
      const elapsed = (performance.now() - started) / 1000;
      const rate = e.loaded / Math.max(elapsed, 0.001);
      const left = elapsed > 1 && rate > 0 ? ` · about ${secs((e.total - e.loaded) / rate)} left` : "";
      setProgress(pct, `${mb(e.loaded)} of ${mb(e.total)} MB · ${Math.floor(pct)}%${left}`);
    });
    xhr.upload.addEventListener("load", () => {
      setProgress(100, "Upload complete · checking the file…");
      cancel.hidden = true;
    });
    xhr.addEventListener("load", () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300 && data.report_url) {
        setProgress(100, "Done · opening your report…");
        window.location.href = data.report_url;
        return;
      }
      showError(data.error ? data.error.message : `Upload failed (HTTP ${xhr.status}). Try again.`);
    });
    xhr.addEventListener("error", () => showError("Upload failed. Check your connection and try again."));
    xhr.addEventListener("abort", () => { reset(); });
    xhr.open("POST", "/api/reports");
    xhr.send(body);
  }

  cancel.addEventListener("click", () => xhr && xhr.abort());
  input.addEventListener("change", () => input.files[0] && send(input.files[0]));
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => { const f = e.dataTransfer.files[0]; if (f) send(f); });
})();
