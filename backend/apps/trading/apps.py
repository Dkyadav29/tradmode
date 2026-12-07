from django.apps import AppConfig


class TradingConfig(AppConfig):
    name = "apps.trading"
    label = "trading"
    verbose_name = "Paper trading"

    def ready(self):
        import os
        import sys

        from django.conf import settings

        # Development: run the market feed inside `manage.py runserver` so prices, resting orders
        # and news update without a second process. Only in the serving process (not the autoreloader parent).
        if settings.MARKET_FEED_IN_WEB and "runserver" in sys.argv and (os.environ.get("RUN_MAIN") == "true" or "--noreload" in sys.argv):
            from .feed import start_in_background

            start_in_background()
