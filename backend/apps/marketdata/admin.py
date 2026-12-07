from django.contrib import admin

from .calendar import clear_holiday_cache
from .models import CorporateAction, DailyBar, Fundamental, Instrument, MarketHoliday, MinuteBar, NewsItem, SyncRun


@admin.register(Instrument)
class InstrumentAdmin(admin.ModelAdmin):
    list_display = ("symbol", "name", "kind", "exchange", "sector", "status", "is_active", "is_benchmark", "display_order")
    list_filter = ("kind", "exchange", "status", "is_active", "sector")
    list_editable = ("status", "is_active", "display_order")
    search_fields = ("symbol", "name", "isin")
    readonly_fields = ("beta", "volatility", "avg_volume", "updated_at")


@admin.register(DailyBar)
class DailyBarAdmin(admin.ModelAdmin):
    list_display = ("instrument", "date", "open", "high", "low", "close", "volume", "provisional", "source")
    list_filter = ("instrument", "provisional", "source")
    date_hierarchy = "date"


@admin.register(MinuteBar)
class MinuteBarAdmin(admin.ModelAdmin):
    list_display = ("instrument", "ts", "open", "high", "low", "close", "volume")
    list_filter = ("instrument",)


@admin.register(CorporateAction)
class CorporateActionAdmin(admin.ModelAdmin):
    list_display = ("instrument", "ex_date", "type", "ratio", "amount", "source")
    list_filter = ("type", "instrument")


@admin.register(MarketHoliday)
class MarketHolidayAdmin(admin.ModelAdmin):
    list_display = ("date", "exchange", "name")
    list_filter = ("exchange",)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        clear_holiday_cache()


@admin.register(NewsItem)
class NewsItemAdmin(admin.ModelAdmin):
    list_display = ("published_at", "source", "headline", "category", "sentiment", "tagger")
    list_filter = ("category", "sentiment", "source", "tagger")
    search_fields = ("headline",)
    list_editable = ("category", "sentiment")


@admin.register(SyncRun)
class SyncRunAdmin(admin.ModelAdmin):
    list_display = ("started_at", "kind", "source", "ok", "rows", "finished_at")
    list_filter = ("kind", "ok", "source")
    readonly_fields = [f.name for f in SyncRun._meta.fields]


@admin.register(Fundamental)
class FundamentalAdmin(admin.ModelAdmin):
    list_display = ("instrument", "period_type", "period_end", "currency", "source", "fetched_at")
    list_filter = ("period_type", "source")
    search_fields = ("instrument__symbol",)
    readonly_fields = ("fetched_at",)
