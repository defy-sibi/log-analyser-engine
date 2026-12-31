"""Service settings, loaded once from the environment (and .env when present)."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import gst


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:////data/defy.db"
    upload_dir: Path = Path("/data/uploads")
    max_upload_mb: int = 100
    max_running_jobs: int = 2
    max_queued_jobs: int = 20
    job_timeout_s: int = 180
    job_memory_mb: int = 1536
    result_ttl_days: int = 7
    rate_limit_per_hour: int = 10
    ip_hash_salt: str = Field(min_length=16)
    sample_report_id: str = ""
    log_level: str = "INFO"
    llm_enabled: bool = False
    feedback_enabled: bool = False  # R9: dropped from the PRD user flow, kept switchable
    # Flight map background: an XYZ raster tile URL ({z}/{y}/{x} or {z}/{x}/{y}). Empty = no basemap, and then
    # nothing about the flight leaves our server. Viewers' browsers fetch tiles from this host directly.
    map_tile_url: str = ("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/"
                         "{z}/{y}/{x}")
    map_attribution: str = "Imagery © Esri, Maxar, Earthstar Geographics, and the GIS User Community"
    map_max_zoom: int = 18
    # DJI flight records (.txt): accepted when this is set. It is the "SDK key" of an "Open API" app at
    # developer.dji.com, and unlocks the encrypted ones. Only the locked keys inside a log are sent to DJI.
    dji_api_key: str = Field(default="", repr=False)
    # Paywall (app/payments.py): on when one provider's two values are set, otherwise every report is free.
    razorpay_key_id: str = ""  # India: UPI, cards, netbanking, in INR
    razorpay_key_secret: str = Field(default="", repr=False)
    paypal_env: Literal["sandbox", "live"] = "sandbox"
    paypal_client_id: str = ""
    paypal_client_secret: str = Field(default="", repr=False)
    report_price: str = "99"  # before GST
    report_currency: str = "INR"
    public_base_url: str = ""  # where buyers are sent back to, e.g. https://logs.defytech.org
    # Who sells the reports. Shown on the contact, terms, privacy and refund pages and on GST invoices. Those pages
    # exist once these are filled in, and Razorpay payments need them.
    seller_name: str = ""  # legal name, as on the GST certificate
    seller_gstin: str = ""
    seller_address: str = ""
    seller_email: str = ""
    seller_phone: str = ""  # optional: left off the pages and invoices when blank
    seller_problem: str = ""  # set below, not by hand: what is wrong with these details
    gst_rate: str = "18"  # percent, added on top of REPORT_PRICE with Razorpay
    gst_sac: str = "998439"  # service code printed on invoices
    job_inline: bool = False  # tests only: run jobs in-process
    # Observability (app/observe.py). LOG_DIR defaults to a "logs" folder next to the database.
    log_dir: Path | None = None
    alert_email_to: str = ""  # set this and SMTP_HOST to get an email when something breaks
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    alert_email_from: str = ""

    @property
    def dji(self) -> bool:
        return bool(self.dji_api_key.strip())

    @model_validator(mode="after")
    def _check_paywall(self):
        if bool(self.razorpay_key_id) != bool(self.razorpay_key_secret):
            raise ValueError("set both RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET, or neither")
        if bool(self.paypal_client_id) != bool(self.paypal_client_secret):
            raise ValueError("set both PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET, or neither")
        if self.razorpay_key_id and self.paypal_client_id:
            raise ValueError("set up Razorpay or PayPal, not both")
        # A slip in the business details must not take the site down: payments and policy pages stay off instead.
        self.seller_gstin = self.seller_gstin.strip().upper()
        needed = {"SELLER_NAME": self.seller_name, "SELLER_GSTIN": self.seller_gstin,
                  "SELLER_ADDRESS": self.seller_address, "SELLER_EMAIL": self.seller_email}
        missing = [k for k, v in needed.items() if not v.strip()]
        self.seller_problem = ""
        if missing and (len(missing) < len(needed) or self.razorpay_key_id):
            self.seller_problem = f"{', '.join(missing)} not set"
        elif self.seller_gstin and not gst.valid_gstin(self.seller_gstin):
            self.seller_problem = "SELLER_GSTIN isn't a valid GSTIN"
        if self.seller_problem:
            self.seller_name = self.seller_gstin = self.razorpay_key_id = self.razorpay_key_secret = ""
        try:
            if not 0 < Decimal(self.gst_rate) <= 40:
                raise ValueError("GST_RATE must be a percentage, like 18")
        except InvalidOperation:
            raise ValueError("GST_RATE must be a percentage, like 18") from None
        if self.paywall:
            self.public_base_url = self.public_base_url.rstrip("/")
            if not self.public_base_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
                raise ValueError("PUBLIC_BASE_URL must be this site's https:// address when the paywall is on")
            try:
                price = Decimal(self.report_price)
                ok = price >= 1 and price == round(price, 2)
            except InvalidOperation:
                ok = False
            if not ok:
                raise ValueError("REPORT_PRICE must be 1 or more with at most 2 decimals, like 99")
            if self.razorpay_key_id and self.report_currency != "INR":
                raise ValueError("REPORT_CURRENCY must be INR with Razorpay")
            if self.paypal_client_id and self.report_currency == "INR":
                raise ValueError("PayPal doesn't take INR: set REPORT_CURRENCY and REPORT_PRICE, e.g. USD and 5.00")
        return self

    @property
    def paywall(self) -> bool:
        return bool(self.razorpay_key_id or self.paypal_client_id)

    @property
    def charges_gst(self) -> bool:
        return bool(self.razorpay_key_id)

    @property
    def report_total(self) -> str:
        """What the buyer pays."""
        return f"{gst.add_tax(self.report_price, self.gst_rate)[1]:.2f}" if self.charges_gst else self.report_price

    def money(self, amount: str) -> str:
        return {"INR": "₹", "USD": "$"}.get(self.report_currency, f"{self.report_currency} ") + amount

    @property
    def price_label(self) -> str:
        """The price with its tax spelled out."""
        if not self.charges_gst:
            return self.money(self.report_price)
        return f"{self.money(self.report_total)} ({self.money(self.report_price)} + {self.gst_rate}% GST)"

    @property
    def resolved_log_dir(self) -> Path:
        if self.log_dir:
            return self.log_dir
        if self.database_url.startswith("sqlite:///"):
            return Path(self.database_url.removeprefix("sqlite:///")).parent / "logs"
        return Path("logs")

    def obs_config(self):
        from app.observe import AlertConfig, ObsConfig

        alert = None
        if self.alert_email_to and self.smtp_host:
            alert = AlertConfig(to=self.alert_email_to, host=self.smtp_host, port=self.smtp_port,
                                user=self.smtp_user, password=self.smtp_password, sender=self.alert_email_from)
        return ObsConfig(log_dir=str(self.resolved_log_dir), level=self.log_level, alert=alert)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
