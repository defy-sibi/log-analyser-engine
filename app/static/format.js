// How readings are written, shared by the report page and its PDF so the two always agree.
(() => {
  const DIGITS = { V: 2, ratio: 2, hdop: 2, A: 1, deg: 1, degC: 1, "%": 1, s: 1, m: 1, "m/s": 1, "m/s/s": 1,
    mAh: 0, count: 0, outputs: 0, "of 5": 0 };
  const FINER = { max_cell_difference: 3 };  // cells differ by thousandths of a volt

  // A measurement: always the same number of decimals for its unit, so 12 V reads as 12.00 V.
  function number(v, unit, name) {
    if (v == null || Number.isNaN(v)) return "—";
    if (typeof v !== "number") return String(v);
    const nd = FINER[name] ?? DIGITS[unit];
    if (nd === undefined) return limit(v);
    const text = v.toFixed(nd);
    if (Number(text) !== 0) return text;
    return v > 0 ? `<${(10 ** -nd).toFixed(nd)}` : (0).toFixed(nd);  // never "0" for a small reading, or "-0"
  }
  const reading = (v, unit, name) => `${number(v, unit, name)} ${v == null ? "" : unit}`.trim();

  // A limit is a setting, not a measurement: shown as it was set, without the noise of 32-bit storage.
  const limit = (v) => (typeof v === "number" ? String(Number(v.toFixed(3)) + 0) : String(v));

  // Seconds from the start of the log. PX4 keeps some messages from before it, so 54 s earlier reads as -0:54.
  function clock(seconds) {
    const s = Math.abs(Math.round(seconds));
    return `${Math.round(seconds) < 0 ? "-" : ""}${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  window.DefyFormat = { reading, limit, clock };
})();
