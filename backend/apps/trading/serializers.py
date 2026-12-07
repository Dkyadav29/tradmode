import json

from rest_framework import serializers

PRICE = {"min_value": 0.01, "max_value": 10_000_000, "required": False, "allow_null": True}


class AnalysisSnapshotSerializer(serializers.Serializer):
    anchorDate = serializers.DateField()
    holdingPeriod = serializers.IntegerField(min_value=1, max_value=2000)
    sampleSize = serializers.IntegerField(min_value=0)
    medianReturn = serializers.FloatField(allow_null=True)
    positiveFrequency = serializers.FloatField(allow_null=True)
    benchmarkMedian = serializers.FloatField(allow_null=True)
    matchDates = serializers.ListField(child=serializers.DateField(), max_length=200)


class OrderInputSerializer(serializers.Serializer):
    clientOrderId = serializers.RegexField(r"^[A-Za-z0-9_\-:.]{8,64}$", help_text="Idempotency key, unique per order attempt")
    symbol = serializers.CharField(max_length=32)
    side = serializers.ChoiceField(choices=["BUY", "SELL"])
    orderType = serializers.ChoiceField(choices=["MARKET", "LIMIT", "SL"])
    product = serializers.ChoiceField(choices=["CNC", "MIS"])
    qty = serializers.IntegerField(min_value=1, max_value=1_000_000)
    limitPrice = serializers.FloatField(**PRICE)
    triggerPrice = serializers.FloatField(**PRICE)
    stopLoss = serializers.FloatField(**PRICE)
    target = serializers.FloatField(**PRICE)
    rationale = serializers.CharField(max_length=4000, required=False, allow_blank=True)
    analysis = AnalysisSnapshotSerializer(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs["orderType"] == "LIMIT" and attrs.get("limitPrice") is None:
            raise serializers.ValidationError({"limitPrice": ["Limit orders need a limit price."]})
        if attrs["orderType"] == "SL" and attrs.get("triggerPrice") is None:
            raise serializers.ValidationError({"triggerPrice": ["Stop-loss orders need a trigger price."]})
        if attrs["orderType"] == "MARKET":
            attrs["limitPrice"] = None
            attrs["triggerPrice"] = None
        if attrs.get("analysis") is not None:
            # Store JSON-native values (dates as strings) exactly as the frontend sent them.
            attrs["analysis"] = json.loads(json.dumps(attrs["analysis"], default=str))
        for k in ("limitPrice", "triggerPrice", "stopLoss", "target"):
            if attrs.get(k) is not None:
                attrs[k] = round(attrs[k], 2)
        return attrs


class JournalPatchSerializer(serializers.Serializer):
    rationale = serializers.CharField(max_length=4000, required=False, allow_blank=True, allow_null=True)
    lessons = serializers.CharField(max_length=4000, required=False, allow_blank=True, allow_null=True)


class ChargeLegSerializer(serializers.Serializer):
    side = serializers.ChoiceField(choices=["BUY", "SELL"])
    product = serializers.ChoiceField(choices=["CNC", "MIS"])
    qty = serializers.FloatField(min_value=0, max_value=10_000_000)
    price = serializers.FloatField(min_value=0, max_value=10_000_000)
    exchange = serializers.ChoiceField(choices=["NSE", "BSE"], required=False)


class ChargeEstimateSerializer(serializers.Serializer):
    legs = ChargeLegSerializer(many=True, max_length=50)
