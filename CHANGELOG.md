# Changelog

Newest first. Each version is a git tag, and the date is the day it was tagged.

## v0.6.3 (2027-01-02)

- **Changed:** before payment, the page counts only the checks that gave a result, and names the others with the reason.
  For DJI logs it also names the checks DJI's log can't support.
- **Fixed:** a damaged section no longer reads as "Not in this log". The report says it's there but couldn't be read, and
  a damaged error section is never called a pass.
- **Fixed:** an analysis the server can't start says so and deletes the uploaded log, instead of waiting forever.

## v0.6.2 (2027-01-02)

- **Fixed:** a damaged setting no longer loses the whole report. It is ignored, and the report names it and says the log
  is probably damaged. If it's a motor's setting, the motor check says which output it couldn't judge.
- **Fixed:** an impossible GPS date no longer loses the report or shows a date in the future. It says "date not logged".
- **Fixed:** battery used is shown when the first or last reading is blank, and is always the same in the header and the
  battery check.
- **Fixed:** a current sensor that reads below zero is reported as wrong, instead of showing "-0.9 A" and "0 mAh".
- **Fixed:** times from before the log starts read as "-0:54" instead of "-1:-54".

## v0.6.1 (2027-01-01)

- **Fixed:** the battery check no longer crashes on ArduPilot logs that record voltage but not current. Voltage is
  judged as normal, and current and mAh are left out.
- **Fixed:** blank readings no longer count as healthy. A check with nothing usable says "Not checked" with what was
  blank, the likely cause and what to do. If only part is blank, the check runs on the rest and says what it left out.
- **Fixed:** time above the vibration limit was added up across the three axes, so it could exceed the flight's length.
- **Fixed:** garbled timestamps in damaged logs no longer stretch the flight or cause false warnings. The report notes
  that the log is damaged.
- **Fixed:** infinite readings, and events or modes with a blank code, no longer crash a check or lose the report.
- **Fixed:** the EKF check now warns on ArduPilot's height variance, so altimeter faults are no longer missed. It is a
  warning only, because ArduPilot's own EKF failsafe doesn't count height.
- **Fixed:** a healthy check no longer quotes a reading past its limit without saying why it passed, such as "brief dips
  to 10.1 V (never under 10.5 V for 2 s or longer)".
- **Fixed:** the page and the PDF show each unit with the same decimals: 116.8 A instead of 117 A, 12.00 V instead of
  12 V, and "<0.01" instead of 0 for a tiny reading.
- **Changed:** PX4's "-1" for an unmeasured current is left out instead of shown as -1 A and 0 mAh.

## v0.6.0 (2026-12-31)

- **Added:** DJI flight records (`.txt`). GPS, battery, and events and failsafes are checked. The other five
  checks are greyed out as "Not available", each with its reason, on the page and in the PDF.
- **Added:** for DJI batteries, the difference between cells, temperature, charge cycles and health.
- **Changed:** the overall result says how many checks ran when some aren't available, such as "Pass (3 of 8 checks)".
  The locked page also lists the checks covered before anyone pays.
- **Setup:** off until `DJI_API_KEY` is set. Only the log's locked keys, its version and its department number are
  sent to DJI, never the flight.
- **Known limits:** DJI warning limits are starting values, not yet calibrated on real flights with faults.

## v0.5.3 (2026-12-26)

- **Changed:** PX4 reports name the EKF limit "test ratio", as PX4 does, instead of "variance".

## v0.5.2 (2026-12-24)

- **Changed:** the seller's GSTIN is shown only on invoices, not on the public pages.

## v0.5.1 (2026-12-24)

- **Changed:** the seller's phone number is optional.
- **Fixed:** missing or wrong business details no longer stop the site from starting.

## v0.5.0 (2026-12-24)

- **Added:** 18% GST on top of the report price with Razorpay. Buyers give their state, and optionally a name or GSTIN.
- **Added:** a numbered GST invoice for each payment, with a PDF download, and a credit note for each Razorpay refund.
- **Added:** contact, terms, privacy and refund pages, shown once the `SELLER_` settings are filled in.
- **Added:** `python -m app.invoices` exports invoices and credit notes as CSV.
- **Fixed:** cleanup no longer deletes a log that is still being uploaded.

## v0.4.0 (2026-12-23)

- **Added:** a paywall. Uploading and the overall result stay free; one payment unlocks the full report. It uses
  Razorpay (UPI, cards, netbanking), with PayPal as an alternative, and is off until keys are set.
- **Added:** payments are rechecked when a locked report is opened and every hour, so closing the tab doesn't lose a
  paid report.
- Reports made before the paywall stay open.

## v0.3.1 (2026-12-20)

- **Added:** an upload progress bar with a cancel button.

## v0.3.0 (2026-12-20)

- **Added:** a flight map on satellite imagery.
- **Changed:** PX4 limits calibrated on 200 public Flight Review logs, which cut false alarms on healthy flights. The
  README's "Thresholds" section has the numbers.

## v0.2.0 (2026-12-19)

First tagged version.

- Eight health checks for ArduPilot Copter (`.bin`) and PX4 multicopter (`.ulg`) logs, with charts, an event timeline
  and a PDF.
- Crash details saved to files for troubleshooting.
- Server setup script, and releases built from version tags.
