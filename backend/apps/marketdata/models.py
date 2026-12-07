from django.db import models


class Instrument(models.Model):
    class Kind(models.TextChoices):
        EQUITY = "EQ", "Equity"
        INDEX = "INDEX", "Index"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        HALTED = "HALTED", "Halted"
        SUSPENDED = "SUSPENDED", "Suspended"
        DELISTED = "DELISTED", "Delisted"

    MARKET_CHOICES = [("IN", "India (NSE/BSE)"), ("US", "United States (NYSE/Nasdaq)")]

    symbol = models.CharField(max_length=32, unique=True, help_text="Symbol shown in the app, e.g. RELIANCE, NIFTY50, AAPL")
    market = models.CharField(max_length=2, choices=MARKET_CHOICES, default="IN", db_index=True)
    currency = models.CharField(max_length=3, default="INR")
    name = models.CharField(max_length=160)
    exchange = models.CharField(max_length=8, default="NSE")
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.EQUITY)
    isin = models.CharField(max_length=12, blank=True)
    sector = models.CharField(max_length=64, blank=True)
    industry = models.CharField(max_length=96, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    lot_size = models.PositiveIntegerField(default=1)
    tick_size = models.DecimalField(max_digits=8, decimal_places=4, default="0.05")
    listed_on = models.DateField(null=True, blank=True)
    delisted_on = models.DateField(null=True, blank=True)
    market_cap_cr = models.FloatField(null=True, blank=True, help_text="Market cap in ₹ crore (optional, admin-maintained)")
    # Ticker per data source, e.g. {"yahoo": "RELIANCE.NS", "kite": "NSE:RELIANCE"}
    source_symbols = models.JSONField(default=dict, blank=True)
    is_benchmark = models.BooleanField(default=False, help_text="Defines the session calendar and beta benchmark")
    is_active = models.BooleanField(default=True, help_text="Included in the app universe")
    in_research = models.BooleanField(
        default=False, db_index=True,
        help_text="Research universe (e.g. NIFTY 500): daily history is ingested for Quant Lab research and decisions, "
                  "without live ticks or the browser dataset",
    )
    display_order = models.PositiveIntegerField(default=100)
    # Statistics recomputed after every ingest
    beta = models.FloatField(null=True, blank=True)
    volatility = models.FloatField(null=True, blank=True)
    avg_volume = models.FloatField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["display_order", "symbol"]

    def __str__(self) -> str:
        return self.symbol


class DailyBar(models.Model):
    """End-of-day OHLCV. Prices are split/bonus-adjusted; dividends are not adjusted."""

    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="daily_bars")
    date = models.DateField()
    open = models.FloatField()
    high = models.FloatField()
    low = models.FloatField()
    close = models.FloatField()
    volume = models.BigIntegerField(default=0)
    # True while the session is in progress (built from intraday bars); replaced by the EOD ingest.
    provisional = models.BooleanField(default=False)
    source = models.CharField(max_length=16, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("instrument", "date")]
        indexes = [models.Index(fields=["instrument", "date"])]
        ordering = ["date"]


class MinuteBar(models.Model):
    """1-minute OHLCV. `ts` is the bar start (timezone-aware)."""

    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="minute_bars")
    ts = models.DateTimeField()
    open = models.FloatField()
    high = models.FloatField()
    low = models.FloatField()
    close = models.FloatField()
    volume = models.BigIntegerField(default=0)
    source = models.CharField(max_length=16, default="")

    class Meta:
        unique_together = [("instrument", "ts")]
        indexes = [models.Index(fields=["instrument", "ts"])]
        ordering = ["ts"]


class Bar5m(models.Model):
    """5-minute OHLCV kept permanently (Yahoo serves the last 60 days; the store keeps growing).
    Used to train and test the same-day (intraday) AI models."""

    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="bars_5m")
    ts = models.DateTimeField()
    open = models.FloatField()
    high = models.FloatField()
    low = models.FloatField()
    close = models.FloatField()
    volume = models.BigIntegerField(default=0)

    class Meta:
        unique_together = [("instrument", "ts")]
        indexes = [models.Index(fields=["instrument", "ts"])]
        ordering = ["ts"]


class CorporateAction(models.Model):
    class Type(models.TextChoices):
        SPLIT = "SPLIT", "Split / bonus"
        BONUS = "BONUS", "Bonus"
        DIVIDEND = "DIVIDEND", "Dividend"
        ADJUST = "ADJUST", "Manual price adjustment"

    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="corporate_actions")
    ex_date = models.DateField()
    type = models.CharField(max_length=10, choices=Type.choices)
    ratio = models.CharField(max_length=20, blank=True, help_text="e.g. 2:1 for splits/bonuses; the price factor itself (0.6054) for ADJUST")
    amount = models.FloatField(null=True, blank=True, help_text="Dividend per share (₹)")
    source = models.CharField(max_length=32, default="")

    class Meta:
        unique_together = [("instrument", "ex_date", "type")]
        ordering = ["-ex_date"]

    @property
    def detail(self) -> str:
        if self.type == self.Type.DIVIDEND:
            return f"₹{self.amount:g} dividend — prices not dividend-adjusted"
        if self.type == self.Type.ADJUST:
            why = self.source.split(":", 1)[1] if ":" in self.source else "vendor missed this event"
            return f"×{self.ratio} manual adjustment applied to earlier bars ({why})"
        return f"{self.ratio} {'bonus' if self.type == self.Type.BONUS else 'split/bonus'} — history adjusted"


class MarketHoliday(models.Model):
    """Exchange trading holidays. Load the official NSE list each year (load_holidays command)."""

    date = models.DateField()
    exchange = models.CharField(max_length=8, default="NSE")
    name = models.CharField(max_length=120)

    class Meta:
        unique_together = [("date", "exchange")]
        ordering = ["date"]

    def __str__(self) -> str:
        return f"{self.date} {self.name}"


class NewsItem(models.Model):
    """A news headline about one or more instruments (or the market).

    Only headline, link, publisher and timestamp are stored, not article text, since
    the source articles belong to their publishers.
    """

    uid = models.CharField(max_length=40, unique=True, help_text="Hash of the normalised headline")
    market = models.CharField(max_length=2, default="IN", db_index=True)
    headline = models.CharField(max_length=400)
    url = models.URLField(max_length=1000)
    source = models.CharField(max_length=120)
    published_at = models.DateTimeField(db_index=True)
    session_date = models.DateField(db_index=True, help_text="First session the market could react")
    symbols = models.JSONField(default=list, blank=True, help_text="Empty = market-wide")
    category = models.CharField(max_length=40)
    sentiment = models.CharField(max_length=10)
    tagger = models.CharField(max_length=40, default="rules", help_text="How category/sentiment were assigned")
    fetched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-published_at"]

    def __str__(self) -> str:
        return self.headline[:80]


class SyncRun(models.Model):
    """One market-data ingest run, for monitoring data freshness."""

    kind = models.CharField(max_length=16)  # history | intraday | feed
    source = models.CharField(max_length=16)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(default=False)
    rows = models.PositiveIntegerField(default=0)
    message = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]


class Fundamental(models.Model):
    """One reported period of a company's financial statements (quarterly 3M or annual 12M), as a dict of
    reported items (revenue, net income, EBITDA, debt, equity, cash, PE, PB, ...). Stored as reported;
    ratios are derived at read time (apps.marketdata.fundamentals.summary)."""

    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="fundamentals")
    period_end = models.DateField()
    period_type = models.CharField(max_length=4)  # 3M | 12M
    data = models.JSONField(default=dict)
    currency = models.CharField(max_length=3, default="INR")
    source = models.CharField(max_length=16, default="")
    fetched_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("instrument", "period_end", "period_type")]
        ordering = ["-period_end"]
        indexes = [models.Index(fields=["instrument", "period_type", "period_end"])]

    def __str__(self) -> str:
        return f"{self.instrument.symbol} {self.period_type} {self.period_end}"


class IndexMembership(models.Model):
    """Point-in-time constituency of an NSE index as a half-open interval [valid_from, valid_to).

    valid_to is NULL while the stock is a current member. Rows are written only by
    apps.marketdata.membership.snapshot(); the history starts at the first snapshot (none was
    recorded before 2026-12-02), so members_on() returns None for earlier dates instead of
    pretending today's survivors were the index back then.
    """

    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="index_memberships")
    index_name = models.CharField(max_length=40, default="NIFTY 500")
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=32, default="")

    class Meta:
        unique_together = [("instrument", "index_name", "valid_from")]
        indexes = [models.Index(fields=["index_name", "valid_from", "valid_to"])]
        ordering = ["index_name", "valid_from"]

    def __str__(self) -> str:
        return f"{self.instrument.symbol} in {self.index_name} from {self.valid_from} to {self.valid_to or 'now'}"
