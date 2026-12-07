from django.core.management.base import BaseCommand

from apps.marketdata.models import Instrument

# Launch universe (NSE large caps + benchmark indices). Admins can add more in /admin.
# (symbol, name, exchange, sector, industry, yahoo ticker, kite ticker)
EQUITIES = [
    ("RELIANCE", "Reliance Industries Ltd", "Energy", "Oil, Gas & Retail"),
    ("TCS", "Tata Consultancy Services Ltd", "IT", "IT Services"),
    ("INFY", "Infosys Ltd", "IT", "IT Services"),
    ("HDFCBANK", "HDFC Bank Ltd", "Banks", "Private Bank"),
    ("ICICIBANK", "ICICI Bank Ltd", "Banks", "Private Bank"),
    ("SBIN", "State Bank of India", "Banks", "Public Sector Bank"),
    ("TMPV", "Tata Motors Passenger Vehicles Ltd", "Auto", "Automobiles"),
    ("BHARTIARTL", "Bharti Airtel Ltd", "Telecom", "Telecom Services"),
    ("ITC", "ITC Ltd", "FMCG", "Diversified FMCG"),
    ("LT", "Larsen & Toubro Ltd", "Capital Goods", "Engineering & Construction"),
    ("ASIANPAINT", "Asian Paints Ltd", "Consumer", "Paints"),
    ("MARUTI", "Maruti Suzuki India Ltd", "Auto", "Automobiles"),
    ("SUNPHARMA", "Sun Pharmaceutical Industries Ltd", "Pharma", "Pharmaceuticals"),
    ("WIPRO", "Wipro Ltd", "IT", "IT Services"),
    ("AXISBANK", "Axis Bank Ltd", "Banks", "Private Bank"),
    ("KOTAKBANK", "Kotak Mahindra Bank Ltd", "Banks", "Private Bank"),
]

US_EQUITIES = [
    ("AAPL", "Apple Inc.", "Technology", "Consumer Electronics"),
    ("MSFT", "Microsoft Corporation", "Technology", "Software"),
    ("NVDA", "NVIDIA Corporation", "Technology", "Semiconductors"),
    ("AMZN", "Amazon.com Inc.", "Consumer", "Internet Retail"),
    ("GOOGL", "Alphabet Inc.", "Communication", "Internet Services"),
    ("META", "Meta Platforms Inc.", "Communication", "Internet Services"),
    ("TSLA", "Tesla Inc.", "Auto", "Electric Vehicles"),
    ("JPM", "JPMorgan Chase & Co.", "Banks", "Diversified Bank"),
    ("V", "Visa Inc.", "Financials", "Payments"),
    ("JNJ", "Johnson & Johnson", "Healthcare", "Pharmaceuticals"),
    ("UNH", "UnitedHealth Group Inc.", "Healthcare", "Health Insurance"),
    ("XOM", "Exxon Mobil Corporation", "Energy", "Oil & Gas"),
    ("WMT", "Walmart Inc.", "Consumer", "Retail"),
    ("PG", "Procter & Gamble Co.", "Consumer", "Household Products"),
    ("HD", "Home Depot Inc.", "Consumer", "Home Improvement"),
    ("KO", "Coca-Cola Co.", "Consumer", "Beverages"),
]

US_INDICES = [
    ("SPX", "S&P 500", "NYSE", "^GSPC", True),
    ("NASDAQ", "NASDAQ Composite", "NASDAQ", "^IXIC", False),
    ("DOW", "Dow Jones Industrial Average", "NYSE", "^DJI", False),
    ("NDX", "NASDAQ-100", "NASDAQ", "^NDX", False),
]

INDICES = [
    ("NIFTY50", "NIFTY 50", "NSE", "^NSEI", "NSE:NIFTY 50", True),
    ("SENSEX", "SENSEX", "BSE", "^BSESN", "BSE:SENSEX", False),
    ("NIFTYBANK", "NIFTY BANK", "NSE", "^NSEBANK", "NSE:NIFTY BANK", False),
    ("NIFTYIT", "NIFTY IT", "NSE", "^CNXIT", "NSE:NIFTY IT", False),
]


class Command(BaseCommand):
    help = "Create or update the default instrument universe (idempotent)."

    def handle(self, *args, **opts):
        created = 0
        for n, (sym, name, sector, industry) in enumerate(EQUITIES):
            _, c = Instrument.objects.update_or_create(
                symbol=sym,
                defaults={
                    "name": name, "exchange": "NSE", "kind": Instrument.Kind.EQUITY, "sector": sector, "industry": industry,
                    "source_symbols": {"yahoo": f"{sym}.NS", "kite": f"NSE:{sym}"}, "display_order": 10 + n,
                },
            )
            created += c
        for n, (sym, name, exch, yahoo, kite, bench) in enumerate(INDICES):
            _, c = Instrument.objects.update_or_create(
                symbol=sym,
                defaults={
                    "name": name, "exchange": exch, "kind": Instrument.Kind.INDEX, "sector": "Index",
                    "source_symbols": {"yahoo": yahoo, "kite": kite}, "is_benchmark": bench, "display_order": n,
                },
            )
            created += c
        for n, (sym, name, sector, industry) in enumerate(US_EQUITIES):
            _, c = Instrument.objects.update_or_create(
                symbol=sym,
                defaults={
                    "name": name, "market": "US", "currency": "USD", "exchange": "US", "kind": Instrument.Kind.EQUITY,
                    "sector": sector, "industry": industry, "source_symbols": {"yahoo": sym, "alpaca": sym}, "display_order": 10 + n,
                },
            )
            created += c
        for n, (sym, name, exch, yahoo, bench) in enumerate(US_INDICES):
            _, c = Instrument.objects.update_or_create(
                symbol=sym,
                defaults={
                    "name": name, "market": "US", "currency": "USD", "exchange": exch, "kind": Instrument.Kind.INDEX, "sector": "Index",
                    "source_symbols": {"yahoo": yahoo}, "is_benchmark": bench, "display_order": n,
                },
            )
            created += c
        # Tata Motors traded as TATAMOTORS until the 2025 demerger; retire any old row.
        Instrument.objects.filter(symbol="TATAMOTORS").update(is_active=False, status=Instrument.Status.DELISTED)
        total = len(EQUITIES) + len(INDICES) + len(US_EQUITIES) + len(US_INDICES)
        self.stdout.write(self.style.SUCCESS(f"Instruments ready ({created} created, {total - created} updated)."))
