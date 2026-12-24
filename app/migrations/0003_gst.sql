-- What an invoice needs, fixed when the buyer goes to pay. NULL on payments made before GST was added.
ALTER TABLE payments ADD COLUMN gst_rate TEXT;
ALTER TABLE payments ADD COLUMN buyer_json TEXT;
-- Opens the buyer's invoice. Separate from the report link, which people share.
ALTER TABLE payments ADD COLUMN invoice_token TEXT;
CREATE UNIQUE INDEX ix_payments_invoice_token ON payments (invoice_token);

-- Issued invoices and credit notes. Rows are never changed or deleted, and numbers run without gaps in each year.
CREATE TABLE tax_documents (
  kind       TEXT NOT NULL CHECK (kind IN ('invoice','credit_note')),
  fy         TEXT NOT NULL,
  seq        INTEGER NOT NULL,
  order_id   TEXT NOT NULL,
  source_id  TEXT NOT NULL UNIQUE,  -- the order for an invoice, the refund for a credit note: one document each
  body_json  TEXT NOT NULL,
  issued_at  TEXT NOT NULL,
  PRIMARY KEY (kind, fy, seq)
);
CREATE INDEX ix_tax_documents_order ON tax_documents (order_id);
