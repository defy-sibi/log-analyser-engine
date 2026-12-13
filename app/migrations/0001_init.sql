CREATE TABLE IF NOT EXISTS reports (
  id                 TEXT PRIMARY KEY,
  status             TEXT NOT NULL CHECK (status IN ('queued','parsing','analysing','done','failed')),
  progress           INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
  error_code         TEXT,
  error_message      TEXT,
  file_name          TEXT NOT NULL,
  file_size          INTEGER NOT NULL,
  engine_version     TEXT NOT NULL,
  thresholds_version TEXT,
  overall            TEXT,
  vehicle            TEXT,
  firmware           TEXT,
  created_at         TEXT NOT NULL,
  started_at         TEXT,
  finished_at        TEXT,
  expires_at         TEXT
);
CREATE INDEX IF NOT EXISTS ix_reports_expires ON reports (expires_at);
CREATE INDEX IF NOT EXISTS ix_reports_status  ON reports (status);

CREATE TABLE IF NOT EXISTS report_bodies (
  report_id  TEXT PRIMARY KEY REFERENCES reports (id) ON DELETE CASCADE,
  body_json  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_signals (
  report_id   TEXT NOT NULL REFERENCES reports (id) ON DELETE CASCADE,
  check_id    TEXT NOT NULL,
  series_json TEXT NOT NULL,
  PRIMARY KEY (report_id, check_id)
);

CREATE TABLE IF NOT EXISTS feedback (
  id                 INTEGER PRIMARY KEY,
  report_id          TEXT REFERENCES reports (id) ON DELETE SET NULL,
  check_id           TEXT NOT NULL,
  check_status       TEXT NOT NULL,
  check_finding      TEXT NOT NULL,
  thresholds_version TEXT,
  verdict            TEXT NOT NULL CHECK (verdict IN ('helpful','wrong')),
  comment            TEXT,
  email              TEXT,
  created_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_stats (
  id                INTEGER PRIMARY KEY,
  created_at        TEXT NOT NULL,
  file_size         INTEGER NOT NULL,
  status            TEXT NOT NULL,
  error_code        TEXT,
  seconds_to_report REAL,
  vehicle           TEXT,
  firmware          TEXT,
  check_statuses    TEXT
);

CREATE TABLE IF NOT EXISTS upload_events (
  id         INTEGER PRIMARY KEY,
  ip_hash    TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_upload_events ON upload_events (ip_hash, created_at);
