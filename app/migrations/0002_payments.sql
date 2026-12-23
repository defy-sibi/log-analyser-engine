-- locked: created while the paywall was on and not paid for yet. Reports from before the paywall stay open.
ALTER TABLE reports ADD COLUMN locked INTEGER NOT NULL DEFAULT 0;

-- No foreign key to reports: the payment record outlives the report, which expires after a few days.
CREATE TABLE payments (
  order_id    TEXT PRIMARY KEY,
  report_id   TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('created','pending','paid','failed')),
  amount      TEXT NOT NULL,
  currency    TEXT NOT NULL,
  approve_url TEXT NOT NULL,
  capture_id  TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX ix_payments_report ON payments (report_id, created_at);
