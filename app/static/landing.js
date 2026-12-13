(() => {
  const drop = document.getElementById("drop");
  const input = document.getElementById("file");
  const err = document.getElementById("err");
  const label = drop.querySelector("strong");

  function showError(msg) { err.textContent = msg; err.hidden = false; label.textContent = "Drop your .bin or .ulg log here"; }

  async function send(file) {
    err.hidden = true;
    label.textContent = `Uploading ${file.name}…`;
    const body = new FormData();
    body.append("file", file);
    try {
      const res = await fetch("/api/reports", { method: "POST", body });
      const data = await res.json();
      if (!res.ok) return showError(data.error ? data.error.message : "Upload failed.");
      window.location.href = data.report_url;
    } catch (e) {
      showError("Upload failed. Check your connection and try again.");
    }
  }

  input.addEventListener("change", () => input.files[0] && send(input.files[0]));
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => { const f = e.dataTransfer.files[0]; if (f) send(f); });
})();
