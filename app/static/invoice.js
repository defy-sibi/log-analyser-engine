// "Download PDF" on the invoice page: the same facts and lines as on the page, laid out on A4 with jsPDF.
(() => {
  const docs = JSON.parse(document.getElementById("docs").textContent);
  const M = 18, RIGHT = 192, INK = [11, 27, 43], MUTED = [77, 92, 107];

  function build(d) {
    const pdf = new window.jspdf.jsPDF({ unit: "mm", format: "a4", compress: true });
    let y = 24;
    const put = (text, x, width, style = "normal", size = 10, color = INK, align = "left") => {
      pdf.setFont("helvetica", style); pdf.setFontSize(size); pdf.setTextColor(...color);
      const lines = pdf.splitTextToSize(String(text), width);
      pdf.text(lines, x, y, { align });
      return lines.length * size * 0.45;
    };
    const rule = () => { pdf.setDrawColor(220, 216, 207); pdf.line(M, y, RIGHT, y); y += 6; };
    y += put(d.title, M, 170, "bold", 18) + 4;
    d.facts.forEach(([label, value]) => {
      const h = put(label, M, 46, "normal", 10, MUTED);
      y += Math.max(h, put(value, M + 50, 124)) + 2;
    });
    y += 4; rule();
    d.lines.forEach(([label, amount], i) => {
      const last = i === d.lines.length - 1;
      if (last) rule();
      const h = put(label, M, 130, last ? "bold" : "normal");
      put(`INR ${amount}`, RIGHT, 40, last ? "bold" : "normal", 10, INK, "right");
      y += h + 3;
    });
    y += 6;
    put(d.note, M, 174, "normal", 8.5, MUTED);
    pdf.save(`${d.number.replaceAll("/", "-")}.pdf`);
  }

  document.querySelectorAll("[data-doc]").forEach((b) => b.addEventListener("click", () => build(docs[b.dataset.doc])));
})();
