"""Live F&O layer tests (BRD v2.0). Brokers are faked: these tests prove the gates, vetoes, kill switch,
OPS cap, contract-master checks, cost engine, sizing, exit policy, rollout gates and audit chain."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.brokers.adapters.base import BrokerError
from apps.brokers.models import BrokerConnection
from apps.marketdata.calendar import IST

from . import audit as xaudit
from . import contracts, costs, events, exits, killswitch, pipeline, rollout, sizing
from .gateway import OrderGateway
from .margin import BrokerMarginSource, EstimateMarginSource, Leg, pre_trade_check
from .models import (AlgoRegistration, Contract, DeploymentState, ExecutionRecord, ExitPlan, FnoConfig, KillSwitchDrill, MarketEvent, ModelRollout)
from .ops import OPS_CAP, OpsLimiter
from .pipeline import LegSpec, MicroSnapshot, Signal
from .vetoes import Rejected

PASSWORD = "Fno-Test-2026!"


def next_weekday(d: date, weekday: int, min_days: int = 1) -> date:
    d = d + timedelta(days=min_days)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d


class FakeAdapter:
    """Stands in for a broker: records every order, answers margin and funds, lists pending orders by tag."""

    def __init__(self, margin_total=150_000.0, cash=2_000_000.0, collateral=0.0, used_total=0.0, used_cash=None, pending=None, fail_margin=False):
        self.placed: list[dict] = []
        self.cancelled: list[str] = []
        self.margin_calls = 0
        self.margin_total, self.cash, self.collateral, self.used_total, self.used_cash = margin_total, cash, collateral, used_total, used_cash
        self.pending = pending or []
        self.fail_margin = fail_margin

    def place_order(self, o):
        self.placed.append(o)
        return {"brokerOrderId": f"BO{len(self.placed)}", "status": "SUBMITTED", "raw": {"order_id": f"BO{len(self.placed)}"}}

    def orders(self):
        return self.pending

    def pending_orders(self, tag=None):
        return [o for o in self.pending if o["status"] == "OPEN" and (not tag or o.get("tag") == tag)]

    def cancel_order(self, oid):
        self.cancelled.append(oid)
        return {"status": "CANCEL_REQUESTED"}

    def positions(self):
        return []

    def basket_margin(self, legs):
        self.margin_calls += 1
        if self.fail_margin:
            raise BrokerError("margin calculator down")
        return {"total": self.margin_total, "span": self.margin_total * 0.8, "exposure": self.margin_total * 0.2, "optionPremium": 0, "raw": {}}

    def funds_detail(self):
        return {"cashAvailable": self.cash, "collateralAvailable": self.collateral, "usedTotal": self.used_total, "usedCash": self.used_cash, "net": self.cash + self.collateral}


class FnoBase(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.now()
        self.today = self.now.astimezone(IST).date()
        self.client = APIClient()
        r = self.client.post("/api/v1/auth/register", {"email": "risk@example.com", "password": PASSWORD, "acceptPrivacy": True}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        self.user = User.objects.get(email="risk@example.com")
        self.user.is_staff = True
        self.user.save()
        self.conn = BrokerConnection.objects.create(user=self.user, broker="zerodha", market="IN", status="CONNECTED", connected_at=self.now, live_trading=True, max_order_value=10_000_000)
        self.conn.set_creds({"api_key": "k", "api_secret": "s", "access_token": "tok"})
        self.conn.save()
        self.reg = AlgoRegistration.objects.create(connection=self.conn, algo_id="ALGO-NSE-0001", strategy_name="Index trend", hosting="broker_integrated", static_ip="203.0.113.10",
                                                   ip_whitelisted_at=self.now, oauth_2fa_tested_at=self.now, status="ACTIVE")
        contracts.seed_lot_revisions()
        cfg = FnoConfig.get()
        cfg.trading_capital = 5_000_000
        cfg.vix_bands = {"default": 20.0, "TRENDING": 22.0}
        cfg.save()
        # contract master: NIFTY futures (front and next month), weekly + monthly options, and a stale-lot Bank Nifty row
        self.fut_exp = date(2026, 12, 29) if self.today < date(2026, 12, 29) else next_weekday(self.today, 1, 20)
        self.next_fut_exp = self.fut_exp + timedelta(days=28)
        self.week_exp = next_weekday(self.today, 1)
        if self.week_exp >= self.fut_exp:
            self.week_exp = self.fut_exp
        self.fut = Contract.objects.create(symbol="NIFTY26DECFUT", underlying="NIFTY", instrument_type="FUT", expiry=self.fut_exp, lot_size=65, is_index=True)
        self.fut_next = Contract.objects.create(symbol="NIFTY27JANFUT", underlying="NIFTY", instrument_type="FUT", expiry=self.next_fut_exp, lot_size=65, is_index=True)
        self.ce = Contract.objects.create(symbol="NIFTY26W24000CE", underlying="NIFTY", instrument_type="CE", expiry=self.week_exp, strike=24000, lot_size=65, is_index=True)
        self.ce_hedge = Contract.objects.create(symbol="NIFTY26W24500CE", underlying="NIFTY", instrument_type="CE", expiry=self.week_exp, strike=24500, lot_size=65, is_index=True)
        self.pe = Contract.objects.create(symbol="NIFTY26W23800PE", underlying="NIFTY", instrument_type="PE", expiry=self.week_exp, strike=23800, lot_size=65, is_index=True)
        self.ce_month = Contract.objects.create(symbol="NIFTY26DEC24000CE", underlying="NIFTY", instrument_type="CE", expiry=self.fut_exp, strike=24000, lot_size=65, is_index=True)
        self.ce_far = Contract.objects.create(symbol="NIFTY27JAN24000CE", underlying="NIFTY", instrument_type="CE", expiry=self.next_fut_exp, strike=24000, lot_size=65, is_index=True)
        self.bn_stale = Contract.objects.create(symbol="BANKNIFTY26DECFUT", underlying="BANKNIFTY", instrument_type="FUT", expiry=self.fut_exp, lot_size=35, is_index=True)
        self.adapter = FakeAdapter()

    def micro(self, call_rising=False, put_rising=False, breadth=65.0, divergence=0.1, age=0):
        return MicroSnapshot(as_of=self.now - timedelta(seconds=age), spot=24050, call_oi_above={"strike": 24100, "oi": 1_200_000 if call_rising else 1_000_000, "oiSessionOpen": 1_000_000},
                             put_oi_below={"strike": 24000, "oi": 1_200_000 if put_rising else 900_000, "oiSessionOpen": 1_000_000}, breadth_adv_pct=breadth, divergence_score=divergence, source="test")

    _n = 0

    def signal(self, **kw):
        # every signal gets its own retry key unless the test is about the retry policy
        FnoBase._n += 1
        base = dict(underlying="NIFTY", direction="LONG", legs=[LegSpec(self.fut.symbol, "BUY")], entry=24050.0, stop=24010.0, target=24130.0, prob=0.62, regime="TRENDING", regime_conf=0.7,
                    meta_viable=True, meta_net_expected=1500.0, model_version="trend-v3", signal_ts=self.now - timedelta(seconds=1), micro=self.micro(), vix=14.0, max_hold_sessions=3,
                    instrument_class="index_futures", strategy_label="Index trend", signal_key=f"sk{FnoBase._n}")
        base.update(kw)
        return Signal(**base)

    def go_live(self, stage="PARTIAL", phase=3):
        st = DeploymentState.get()
        st.phase = phase
        st.save()
        r = rollout.create("trend-v3", 0.004, 0.001, 0.009, user=self.user)
        r.stage = stage
        r.save()
        return r


# --------------------------------------------------------------------------- hard-coded limits
class OpsCapTests(TestCase):
    def test_nine_per_rolling_second_not_ten(self):
        lim = OpsLimiter()
        t0 = 1000.0
        results = [lim.try_acquire("NSE-FO", now=t0 + i * 0.05)[0] for i in range(10)]
        self.assertEqual(results, [True] * 9 + [False])
        self.assertFalse(lim.try_acquire("NSE-FO", now=t0 + 0.99)[0])     # still inside the 1 s window
        self.assertFalse(lim.try_acquire("NSE-FO", now=t0 + 1.05)[0])     # safety margin: 1.05 s is still inside the 1.1 s window
        self.assertTrue(lim.try_acquire("NSE-FO", now=t0 + 1.15)[0])      # first order has aged out
        self.assertEqual(OPS_CAP, 9)

    def test_cap_cannot_be_raised(self):
        with self.assertRaises(ValueError):
            OpsLimiter(cap=10)

    def test_segments_are_independent(self):
        lim = OpsLimiter()
        for i in range(9):
            lim.try_acquire("NSE-FO", now=100 + i * 0.01)
        self.assertFalse(lim.try_acquire("NSE-FO", now=100.5)[0])
        self.assertTrue(lim.try_acquire("BSE-FO", now=100.5)[0])


class CostEngineTests(TestCase):
    def test_options_on_premium_futures_on_notional(self):
        cfg = costs.FO_DEFAULT_CHARGE_CONFIG
        cheap = costs.leg_charges(cfg, "CE", "SELL", 65, 10.0)       # premium turnover 650
        rich = costs.leg_charges(cfg, "CE", "SELL", 65, 500.0)       # premium turnover 32,500
        self.assertEqual(cheap["basis"], "premium")
        self.assertAlmostEqual(cheap["stt"], 650 * 0.0015, delta=0.006)
        self.assertAlmostEqual(rich["stt"], 32_500 * 0.0015, delta=0.006)
        # a flat % of notional (24,000 x 65 = 1.56 crore) would charge both the same and overstate the cheap option by orders of magnitude
        flat = 24_000 * 65 * 0.0015
        self.assertGreater(flat / cheap["stt"], 1000)
        fut_sell = costs.leg_charges(cfg, "FUT", "SELL", 65, 24_000.0)
        fut_buy = costs.leg_charges(cfg, "FUT", "BUY", 65, 24_000.0)
        self.assertEqual(fut_sell["basis"], "notional")
        self.assertAlmostEqual(fut_sell["stt"], round(1_560_000 * 0.0005, 2))
        self.assertEqual(fut_buy["stt"], 0)
        self.assertAlmostEqual(fut_buy["stampDuty"], round(1_560_000 * 0.00002, 2))
        self.assertAlmostEqual(fut_sell["gst"], round((20 + fut_sell["exchangeTxn"] + fut_sell["sebi"]) * 0.18, 2), places=1)

    def test_viability_after_costs(self):
        cfg = costs.FO_DEFAULT_CHARGE_CONFIG
        out = costs.net_expected_return(300.0, cfg, [{"instrumentType": "FUT", "side": "BUY", "qty": 65, "entry": 24_000, "exit": 24_010}])
        self.assertFalse(out["viable"])   # ~ 1,000 of statutory + brokerage costs on a 300 gross edge
        out2 = costs.net_expected_return(5_000.0, cfg, [{"instrumentType": "FUT", "side": "BUY", "qty": 65, "entry": 24_000, "exit": 24_080}])
        self.assertTrue(out2["viable"])


class SizingTests(TestCase):
    def test_formula_and_multiplier(self):
        lpl = sizing.loss_per_lot(40, 65, 1.0, 100.0)        # 2,600 + 100
        self.assertEqual(lpl, 2700.0)
        full = sizing.lots_for(5_000_000, 0.5, lpl)
        self.assertEqual((full.lots, full.risk_budget), (9, 25_000.0))
        quarter = sizing.lots_for(5_000_000, 0.5, lpl, multiplier=0.25)
        self.assertEqual((quarter.lots, quarter.binding), (2, "multiplier"))
        self.assertEqual(sizing.lots_for(5_000_000, 0.5, lpl, max_lots=3).lots, 3)

    def test_daily_loss_and_heat_vetoes(self):
        with self.assertRaises(Rejected) as cm:
            sizing.risk_vetoes(capital=1_000_000, day_pnl=-15_000, open_risk=0, new_risk=5_000, daily_loss_limit_pct=1.5, heat_cap_pct=4)
        self.assertEqual(cm.exception.code, "S03_RISK_LIMIT")
        with self.assertRaises(Rejected):
            sizing.risk_vetoes(capital=1_000_000, day_pnl=0, open_risk=35_000, new_risk=6_000, daily_loss_limit_pct=1.5, heat_cap_pct=4)
        ok = sizing.risk_vetoes(capital=1_000_000, day_pnl=-5_000, open_risk=20_000, new_risk=10_000, daily_loss_limit_pct=1.5, heat_cap_pct=4)
        self.assertEqual(ok["heatAfterPct"], 3.0)


# --------------------------------------------------------------------------- contracts and series
class ContractTests(FnoBase):
    def test_circular_lots(self):
        self.assertEqual(contracts.expected_lot("NIFTY", date(2026, 1, 6)), 65)
        self.assertEqual(contracts.expected_lot("NIFTY", date(2025, 12, 23)), 75)
        self.assertEqual(contracts.expected_lot("BANKNIFTY", date(2026, 1, 27)), 30)
        self.assertIsNone(contracts.expected_lot("RELIANCE", date(2026, 6, 30)))

    def test_stale_master_lot_is_vetoed(self):
        with self.assertRaises(Rejected) as cm:
            contracts.validate_contract(self.bn_stale, self.today)
        self.assertEqual(cm.exception.code, "V06_LOT_SIZE")
        with self.assertRaises(Rejected) as cm:
            contracts.verify_order_lot({"symbol": self.fut.symbol, "lot_size": 75, "qty": 150})
        self.assertEqual(cm.exception.code, "V06_LOT_SIZE")
        with self.assertRaises(Rejected):
            contracts.verify_order_lot({"symbol": self.fut.symbol, "lot_size": 65, "qty": 100})
        self.assertEqual(contracts.verify_order_lot({"symbol": self.fut.symbol, "lot_size": 65, "qty": 130}).lot_size, 65)

    def test_series_validation(self):
        self.assertEqual(contracts.validate_contract(self.fut, self.today)["series"], "front-month")
        with self.assertRaises(Rejected) as cm:
            contracts.validate_contract(self.fut_next, self.today)
        self.assertEqual(cm.exception.code, "S04_SERIES")
        contracts.validate_contract(self.ce, self.today)
        contracts.validate_contract(self.ce_month, self.today)
        with self.assertRaises(Rejected):
            contracts.validate_contract(self.ce_far, self.today)
        expired = Contract.objects.create(symbol="NIFTY25DECFUT", underlying="NIFTY", instrument_type="FUT", expiry=date(2025, 12, 30), lot_size=75, is_index=True)
        with self.assertRaises(Rejected) as cm:
            contracts.validate_contract(expired, self.today)
        self.assertIn("expired", cm.exception.reason)

    def test_load_rows_from_kite_columns(self):
        res = contracts.load_rows([
            {"instrument_token": "1", "exchange_token": "2", "tradingsymbol": "FINNIFTY26DECFUT", "name": "FINNIFTY", "expiry": "2026-12-29", "strike": "0", "tick_size": "0.05", "lot_size": "60", "instrument_type": "FUT", "segment": "NFO-FUT", "exchange": "NFO"},
            {"tradingsymbol": "RELIANCE", "name": "RELIANCE", "instrument_type": "EQ", "exchange": "NSE"},
        ], "kite")
        self.assertEqual((res["created"], res["skipped"]), (1, 1))
        c = Contract.objects.get(symbol="FINNIFTY26DECFUT")
        self.assertTrue(c.is_index and c.source_keys["kite"] == "1")


# --------------------------------------------------------------------------- margin
class MarginTests(FnoBase):
    def legs(self):
        return [Leg(self.fut.symbol, "FUT", "BUY", 130, 24050.0, "NIFTY", True, self.fut_exp, 24050.0)]

    def test_shortfalls_and_cash_ratio(self):
        q = pre_trade_check(BrokerMarginSource(self.conn, FakeAdapter(margin_total=150_000, cash=200_000)), self.legs(), 50)
        self.assertEqual((q.total, q.cash_required, q.source), (150_000, 75_000, "broker:zerodha"))
        with self.assertRaises(Rejected) as cm:
            pre_trade_check(BrokerMarginSource(self.conn, FakeAdapter(margin_total=150_000, cash=100_000)), self.legs(), 50)
        self.assertEqual(cm.exception.code, "V03_MARGIN_SHORTFALL")
        with self.assertRaises(Rejected) as cm:    # total fits with collateral but the cash component does not
            pre_trade_check(BrokerMarginSource(self.conn, FakeAdapter(margin_total=150_000, cash=50_000, collateral=500_000)), self.legs(), 50)
        self.assertEqual(cm.exception.code, "V03_MARGIN_SHORTFALL")
        with self.assertRaises(Rejected) as cm:    # existing book funded 20% in cash: post-trade ratio falls below 50%
            pre_trade_check(BrokerMarginSource(self.conn, FakeAdapter(margin_total=100_000, cash=100_000, collateral=900_000, used_total=1_000_000, used_cash=200_000)), self.legs(), 50)
        self.assertEqual(cm.exception.code, "V04_CASH_RATIO")

    def test_margin_source_unavailable_is_a_veto_not_an_estimate(self):
        with self.assertRaises(Rejected) as cm:
            pre_trade_check(BrokerMarginSource(self.conn, FakeAdapter(fail_margin=True)), self.legs(), 50)
        self.assertEqual(cm.exception.code, "S08_MARGIN_SOURCE")

    def test_estimate_only_labelled_as_estimate(self):
        q = pre_trade_check(EstimateMarginSource(cash=5_000_000), self.legs(), 50)
        self.assertEqual(q.source, "estimate")
        self.assertAlmostEqual(q.total, 130 * 24050 * 0.11, places=0)


# --------------------------------------------------------------------------- kill switch and gateway
class KillSwitchTests(FnoBase):
    def test_trigger_blocks_gateway_and_drill_is_logged(self):
        fake = FakeAdapter(pending=[{"id": "P1", "status": "OPEN", "tag": self.reg.tag}, {"id": "P2", "status": "OPEN", "tag": self.reg.tag}, {"id": "P3", "status": "OPEN", "tag": "other"}, {"id": "P4", "status": "COMPLETE", "tag": self.reg.tag}])
        gw = OrderGateway(self.reg, limiter=OpsLimiter())
        self.assertEqual(gw.preflight(self.now)["algoId"], "ALGO-NSE-0001")
        with mock.patch("apps.fno.killswitch.adapter_for", return_value=fake):
            d = killswitch.run_drill(registration=self.reg, operator=self.user, reset_after=False)
        self.assertTrue(d.passed and d.post_trigger_attempt_rejected and d.rejection_code == "V01_KILL_SWITCH")
        self.assertEqual((d.pending_before, d.pending_cancelled, fake.cancelled), (2, 2, ["P1", "P2"]))
        with self.assertRaises(Rejected) as cm:
            gw.preflight(self.now)
        self.assertEqual(cm.exception.code, "V01_KILL_SWITCH")
        with self.assertRaises(Rejected):
            gw.release({"symbol": self.fut.symbol, "side": "BUY", "order_type": "MARKET", "qty": 65, "lot_size": 65}, order_ref="x", adapter=fake)
        self.assertEqual(fake.placed, [])
        self.assertTrue(ExecutionRecord.objects.filter(stage="KILL").exists())
        with self.assertRaises(ValueError):
            killswitch.reset(registration=self.reg, user=self.user, note="")
        killswitch.reset(registration=self.reg, user=self.user, note="drill over")
        self.assertEqual(gw.preflight(self.now)["opsCap"], 9)

    def test_real_trigger_revokes_session_and_live_flag(self):
        with mock.patch("apps.fno.killswitch.adapter_for", return_value=FakeAdapter()):
            killswitch.trigger(registration=None, user=self.user, reason="runaway")
        self.conn.refresh_from_db()
        self.assertEqual((self.conn.live_trading, self.conn.status, self.conn.creds.get("access_token")), (False, "EXPIRED", ""))
        self.assertTrue(killswitch.is_triggered(self.reg)[0])

    def test_gateway_session_and_algo_vetoes(self):
        gw = OrderGateway(self.reg, limiter=OpsLimiter())
        self.reg.status = "SUSPENDED"
        self.reg.save()
        with self.assertRaises(Rejected) as cm:
            gw.preflight(self.now)
        self.assertEqual(cm.exception.code, "V09_ALGO_ID")
        self.reg.status, self.reg.hosting = "ACTIVE", "independent_vps"
        self.reg.save()
        with self.assertRaises(Rejected) as cm:
            gw.preflight(self.now)
        self.assertEqual(cm.exception.code, "S13_HOSTING")
        self.reg.hosting = "broker_hosted"
        self.reg.save()
        self.conn.connected_at = self.now - timedelta(days=1)
        self.conn.save()
        with self.assertRaises(Rejected) as cm:
            gw.preflight(self.now)
        self.assertEqual(cm.exception.code, "V10_SESSION")
        self.conn.connected_at = self.now
        self.conn.save()
        self.reg.static_ip = None
        self.reg.save()
        with self.assertRaises(Rejected) as cm:
            gw.preflight(self.now)
        self.assertEqual(cm.exception.code, "V10_SESSION")

    def test_ops_cap_enforced_at_release(self):
        lim = OpsLimiter()
        gw = OrderGateway(self.reg, limiter=lim)
        fake = FakeAdapter()
        for _ in range(9):
            lim.try_acquire("NSE-FO")
        with self.assertRaises(Rejected) as cm:
            gw.release({"symbol": self.fut.symbol, "side": "BUY", "order_type": "MARKET", "qty": 65, "lot_size": 65, "client_order_id": "c1"}, order_ref="r1", adapter=fake)
        self.assertEqual((cm.exception.code, fake.placed), ("V02_OPS_CAP", []))
        lim.reset()
        r = gw.release({"symbol": self.fut.symbol, "side": "BUY", "order_type": "MARKET", "qty": 65, "lot_size": 65, "client_order_id": "c1"}, order_ref="r1", adapter=fake)
        self.assertEqual((r["status"], fake.placed[0]["tag"], fake.placed[0]["exchange"], fake.placed[0]["product"]), ("ACK", "ALGO-NSE-0001", "NFO", "NRML"))


# --------------------------------------------------------------------------- pipeline
class PipelineTests(FnoBase):
    def go(self, sig, **kw):
        kw.setdefault("limiter", OpsLimiter())
        kw.setdefault("now", self.now)
        return pipeline.run(sig, registration=self.reg, **kw)

    def test_micro_veto_happens_before_any_margin_call(self):
        fake = FakeAdapter()
        res = self.go(self.signal(micro=self.micro(call_rising=True)), dry_run=True, margin_source=BrokerMarginSource(self.conn, fake))
        self.assertEqual((res.veto, fake.margin_calls, res.released), ("V07_STRIKE_OI", 0, False))
        self.assertEqual([s.step for s in res.steps], [1, 2])
        rec = ExecutionRecord.objects.get(stage="VETO", order_ref=res.order_ref)
        self.assertEqual((rec.veto_code, rec.data["step"], rec.model_version), ("V07_STRIKE_OI", 2, "trend-v3"))

    def test_every_mandated_veto_has_a_code(self):
        fake = FakeAdapter()
        src = BrokerMarginSource(self.conn, fake)
        cases = {
            "V07_STRIKE_OI": dict(micro=None),
            "V08_DIVERGENCE": dict(micro=self.micro(divergence=0.9)),
            "S10_BREADTH": dict(micro=self.micro(breadth=40)),
            "S05_DATA_STALE": dict(micro=self.micro(age=30)),
            "S01_SIGNAL_GATE": dict(prob=0.5),
            "S04_SERIES": dict(legs=[LegSpec(self.fut_next.symbol, "BUY")]),
            "V06_LOT_SIZE": dict(underlying="BANKNIFTY", legs=[LegSpec(self.bn_stale.symbol, "BUY")]),
            "S11_NAKED_SHORT": dict(legs=[LegSpec(self.ce.symbol, "SELL")], direction="SHORT", micro=self.micro(breadth=40)),
        }
        for code, kw in cases.items():
            res = self.go(self.signal(**kw), dry_run=True, margin_source=src)
            self.assertEqual(res.veto, code, f"{code}: {res.reason}")
        self.assertEqual(fake.margin_calls, 0)
        for code in ("V03_MARGIN_SHORTFALL", "V04_CASH_RATIO"):
            fk = FakeAdapter(cash=20_000) if code.startswith("V03") else FakeAdapter(margin_total=100_000, cash=100_000, collateral=900_000, used_total=1_000_000, used_cash=100_000)
            res = self.go(self.signal(), dry_run=True, margin_source=BrokerMarginSource(self.conn, fk))
            self.assertEqual(res.veto, code, res.reason)
        with mock.patch("apps.fno.killswitch.adapter_for", return_value=FakeAdapter()):
            killswitch.trigger(registration=self.reg, user=self.user, reason="test", revoke_session=False)
        res = self.go(self.signal(), dry_run=True, margin_source=src)
        self.assertEqual(res.veto, "V01_KILL_SWITCH")
        killswitch.reset(registration=self.reg, user=self.user, note="re-arm")
        lim = OpsLimiter()
        for _ in range(9):
            lim.try_acquire("NSE-FO")
        res = self.go(self.signal(), dry_run=True, margin_source=src, limiter=lim)
        self.assertEqual(res.veto, "V02_OPS_CAP")
        self.reg.status = "INACTIVE"
        self.reg.save()
        res = self.go(self.signal(), dry_run=True, margin_source=src)
        self.assertEqual(res.veto, "V09_ALGO_ID")
        self.reg.status = "ACTIVE"
        self.reg.save()
        self.conn.status = "EXPIRED"
        self.conn.save()
        res = self.go(self.signal(), dry_run=True, margin_source=src)
        self.assertEqual(res.veto, "V10_SESSION")
        self.conn.status = "CONNECTED"
        self.conn.save()
        MarketEvent.objects.create(date=self.today, name="RBI policy", kind="RBI", weight=0.3)
        res = self.go(self.signal(), dry_run=True, margin_source=src)
        self.assertEqual(res.veto, "V05_EVENT_BLACKOUT")
        res = self.go(self.signal(event_strategy_active=True, signal_key="evt"), dry_run=True, margin_source=src)
        self.assertIsNone(res.veto or None, res.reason)
        codes = set(ExecutionRecord.objects.filter(stage="VETO").values_list("veto_code", flat=True))
        for c in ("V01_KILL_SWITCH", "V02_OPS_CAP", "V03_MARGIN_SHORTFALL", "V04_CASH_RATIO", "V05_EVENT_BLACKOUT", "V06_LOT_SIZE", "V07_STRIKE_OI", "V08_DIVERGENCE", "V09_ALGO_ID", "V10_SESSION"):
            self.assertIn(c, codes)

    def test_dry_run_constructs_but_never_sends(self):
        fake = FakeAdapter()
        res = self.go(self.signal(), dry_run=True, margin_source=BrokerMarginSource(self.conn, fake), adapter=fake)
        self.assertEqual((res.veto, res.released, fake.placed, fake.margin_calls), ("", False, [], 1))
        self.assertEqual([s.step for s in res.steps], [1, 2, 3, 4, 5, 6])
        o = res.orders[0]
        self.assertEqual((o["lot_size"], o["qty"] % 65, o["product"], o["exchange"]), (65, 0, "NRML", "NFO"))
        self.assertEqual(res.size["lots"], o["lots"])
        self.assertEqual(res.margin["source"], "broker:zerodha")
        stages = list(ExecutionRecord.objects.filter(order_ref=res.order_ref).values_list("stage", flat=True))
        self.assertEqual(stages, ["SIGNAL", "SHADOW"])
        self.assertEqual(xaudit.verify_chain()["ok"], True)
        # reconciliation record written in paper mode when a broker source is used
        from .models import MarginReconciliation
        self.assertEqual(MarginReconciliation.objects.count(), 1)

    def test_live_requires_phase_and_rollout(self):
        fake = FakeAdapter()
        res = self.go(self.signal(), dry_run=False, adapter=fake)
        self.assertEqual(res.veto, "S06_ROLLOUT_STAGE")
        r = rollout.create("trend-v3", 0.004, 0.001, 0.009, user=self.user)      # SHADOW
        res = self.go(self.signal(signal_key="k2"), dry_run=False, adapter=fake)
        self.assertEqual(res.veto, "S07_PHASE")                                    # phase 0 first
        st = DeploymentState.get()
        st.phase = 3
        st.save()
        res = self.go(self.signal(signal_key="k3"), dry_run=False, adapter=fake)
        self.assertEqual(res.veto, "S06_ROLLOUT_STAGE")                            # shadow: no orders
        self.assertEqual(fake.placed, [])

    def test_live_release_tags_algo_id_and_creates_exit_plan(self):
        self.go_live("PARTIAL", 3)
        fake = FakeAdapter()
        res = self.go(self.signal(), dry_run=False, adapter=fake)
        self.assertEqual((res.veto, res.released, len(fake.placed)), ("", True, 1), res.reason)
        o = fake.placed[0]
        self.assertEqual((o["tag"], o["algo_id"], o["exchange"], o["product"], o["lot_size"]), ("ALGO-NSE-0001", "ALGO-NSE-0001", "NFO", "NRML", 65))
        self.assertEqual(res.size["sizeMultiplier"]["multiplier"], 0.25)
        self.assertEqual(o["qty"], res.size["lots"] * 65)
        self.assertEqual(res.size["lots"], res.size["lotsBeforeMultiplier"] // 4)
        stages = list(ExecutionRecord.objects.filter(order_ref=res.order_ref).values_list("stage", flat=True))
        self.assertEqual(stages, ["SIGNAL", "RELEASED", "ACK"])
        plan = ExitPlan.objects.get(pk=res.exit_plans[0])
        self.assertEqual((plan.stop, plan.target, plan.filled_qty, plan.status), (24010.0, 24130.0, o["qty"], "OPEN"))
        self.assertIsNone(plan.expiry_force_close_at)   # long future: no expiry-day force close

    def test_broker_rejection_is_logged_not_retried(self):
        self.go_live("FULL", 5)
        fake = FakeAdapter()
        fake.place_order = mock.Mock(side_effect=BrokerError("RMS: insufficient"))
        res = self.go(self.signal(), dry_run=False, adapter=fake)
        self.assertEqual((res.released, fake.place_order.call_count), (False, 1))
        self.assertIn("rejected by broker", res.reason)
        self.assertTrue(ExecutionRecord.objects.filter(order_ref=res.order_ref, stage="REJECTED").exists())

    def test_retry_policy(self):
        src = BrokerMarginSource(self.conn, FakeAdapter())
        lim = OpsLimiter()
        for _ in range(9):
            lim.try_acquire("NSE-FO")
        res = self.go(self.signal(retry_allowed=True, signal_key="rk"), dry_run=True, margin_source=src, limiter=lim)
        self.assertEqual(res.veto, "V02_OPS_CAP")
        self.assertIsNotNone(res.retry_after)
        res2 = self.go(self.signal(retry_allowed=True, signal_key="rk"), dry_run=True, margin_source=src, limiter=OpsLimiter(), now=self.now + timedelta(seconds=5))
        self.assertEqual(res2.veto, "S09_RETRY_LIMIT")              # cooldown not elapsed
        res3 = self.go(self.signal(retry_allowed=True, signal_key="rk", micro=self.micro(age=-40)), dry_run=True, margin_source=src, limiter=OpsLimiter(), now=self.now + timedelta(seconds=40))
        self.assertEqual(res3.veto, "")                              # one re-attempt permitted
        res4 = self.go(self.signal(retry_allowed=True, signal_key="other", micro=self.micro(call_rising=True)), dry_run=True, margin_source=src)
        res5 = self.go(self.signal(retry_allowed=True, signal_key="other", micro=self.micro(age=-60)), dry_run=True, margin_source=src, now=self.now + timedelta(seconds=60))
        self.assertEqual((res4.veto, res5.veto), ("V07_STRIKE_OI", "S09_RETRY_LIMIT"))   # non-transient: discarded for the session

    def test_event_adjusted_vix_reduces_or_vetoes(self):
        src = BrokerMarginSource(self.conn, FakeAdapter())
        nxt = events.next_sessions(self.today, 2)[-1]
        MarketEvent.objects.create(date=nxt, name="Fed", kind="FED", weight=0.25, blackout_sessions_before=0, blackout_session_of=True)
        full = self.go(self.signal(vix=15.0, signal_key="a"), dry_run=True, margin_source=src)
        reduced = self.go(self.signal(vix=18.0, signal_key="b"), dry_run=True, margin_source=src)       # 18 x 1.25 = 22.5 <= 22 x 1.1 -> reduce
        vetoed = self.go(self.signal(vix=20.0, signal_key="c"), dry_run=True, margin_source=src)        # 25 > 24.2 -> veto
        self.assertEqual((full.veto, reduced.veto, vetoed.veto), ("", "", "S02_VOLATILITY"))
        self.assertEqual(reduced.size["volatilityMultiplier"], 0.5)
        self.assertEqual(reduced.size["lots"], full.size["lots"] // 2)

    def test_hedged_short_option_structure_orders_hedge_first(self):
        self.go_live("FULL", 5)
        fake = FakeAdapter()
        sig = self.signal(direction="SHORT", legs=[LegSpec(self.ce.symbol, "SELL", "primary", 120.0), LegSpec(self.ce_hedge.symbol, "BUY", "hedge", 40.0)], entry=120.0, stop=180.0, target=40.0,
                          instrument_class="index_options", micro=self.micro(breadth=40))
        res = self.go(sig, dry_run=False, adapter=fake)
        self.assertEqual((res.veto, res.released, len(fake.placed)), ("", True, 2), res.reason)
        self.assertEqual([(o["symbol"], o["side"]) for o in fake.placed], [(self.ce_hedge.symbol, "BUY"), (self.ce.symbol, "SELL")])
        plan = ExitPlan.objects.get(pk=res.exit_plans[0])
        self.assertEqual(plan.expiry_force_close_at, datetime.combine(self.week_exp, time(14, 30), tzinfo=IST))

    def test_signal_from_dict(self):
        sig = pipeline.signal_from_dict({"underlying": "nifty", "direction": "long", "legs": [{"symbol": self.fut.symbol, "side": "buy"}], "entry": 24050, "stop": 24010, "prob": 0.6, "regimeConf": 0.7,
                                         "metaViable": True, "modelVersion": "m1", "signalTs": self.now.isoformat(), "micro": {"asOf": self.now.isoformat(), "spot": 24050, "breadthAdvPct": 70}})
        self.assertEqual((sig.underlying, sig.direction, sig.legs[0].role, sig.micro.breadth_adv_pct), ("NIFTY", "LONG", "primary", 70))


# --------------------------------------------------------------------------- exit policy
class ExitPolicyTests(FnoBase):
    def plan(self, side="BUY", contract=None, stop=23990.0, target=24150.0, hold=2):
        return exits.create_plan(order_ref="fo_x", registration=self.reg, contract=contract or self.fut, side=side, filled_qty=130, entry_price=24050.0 if side == "BUY" else 120.0,
                                 stop=stop, target=target, max_hold_sessions=hold, now=self.now)

    def test_stops_only_tighten(self):
        p = self.plan()
        p.tighten(stop=24000.0, target=24120.0, by="model")
        self.assertEqual((p.stop, p.target, len(p.adjustments)), (24000.0, 24120.0, 2))
        with self.assertRaises(ValueError):
            p.tighten(stop=23980.0)
        with self.assertRaises(ValueError):
            p.tighten(target=24200.0)
        with self.assertRaises(ValueError):
            exits.create_plan(order_ref="bad", registration=self.reg, contract=self.fut, side="BUY", filled_qty=65, entry_price=100, stop=110, target=None, max_hold_sessions=1)

    def test_evaluate_and_expiry_force_close(self):
        p = self.plan()
        self.assertIsNone(exits.evaluate(p, 24060.0, self.now))
        self.assertEqual(exits.evaluate(p, 23985.0, self.now), "STOP")
        self.assertEqual(exits.evaluate(p, 24160.0, self.now), "TARGET")
        self.assertEqual(exits.evaluate(p, 24060.0, p.max_hold_until + timedelta(seconds=1)), "TIME")
        short = self.plan(side="SELL", contract=self.ce, stop=180.0, target=40.0, hold=30)
        force = datetime.combine(self.week_exp, time(14, 30), tzinfo=IST)
        self.assertEqual(short.expiry_force_close_at, force)
        self.assertIsNone(exits.evaluate(short, 100.0, force - timedelta(minutes=1)))
        self.assertEqual(exits.evaluate(short, 100.0, force), "EXPIRY_FORCE_CLOSE")
        self.assertEqual(exits.evaluate(short, 190.0, force - timedelta(hours=2)), "STOP")

    def test_exit_goes_through_gateway_and_kill_switch_hands_over(self):
        p = self.plan()
        fake = FakeAdapter()
        out = exits.submit_exit(p, "STOP", adapter=fake, now=self.now)
        self.assertEqual((out["status"], fake.placed[0]["side"], fake.placed[0]["qty"], fake.placed[0]["tag"]), ("ACK", "SELL", 130, "ALGO-NSE-0001"))
        p.refresh_from_db()
        self.assertEqual(p.status, "CLOSING")
        p2 = self.plan()
        with mock.patch("apps.fno.killswitch.adapter_for", return_value=FakeAdapter()):
            killswitch.trigger(registration=self.reg, user=self.user, reason="halt", revoke_session=False)
        out = exits.submit_exit(p2, "TARGET", adapter=fake, now=self.now)
        p2.refresh_from_db()
        self.assertEqual((out["status"], p2.status, len(fake.placed)), ("MANUAL", "MANUAL", 1))

    def test_sweep_and_open_risk(self):
        self.plan()
        self.assertEqual(exits.open_risk(self.reg), 60 * 130)
        out = exits.sweep({self.fut.symbol: 23900.0}, now=self.now, dry_run=True)
        self.assertEqual((len(out), out[0]["status"]), (1, "DRY_RUN"))


# --------------------------------------------------------------------------- rollout
class RolloutTests(FnoBase):
    def test_stage_gates_and_rollback(self):
        prev = rollout.create("trend-v2", 0.003, 0.001, 0.006, user=self.user)
        prev.stage = "FULL"
        prev.save()
        r = rollout.create("trend-v3", 0.004, 0.001, 0.009, previous=prev, user=self.user)
        self.assertEqual(r.stage, "SHADOW")
        with self.assertRaises(ValueError):
            rollout.advance(r, self.user)
        for i in range(5):
            rollout.record_session(r, self.today - timedelta(days=i), [0.004, 0.003])
        rollout.advance(r, self.user)
        self.assertEqual((r.stage, r.sessions, r.trade_returns), ("PARTIAL", [], []))
        for i in range(10):
            rollout.record_session(r, self.today - timedelta(days=i), [0.005, 0.004])
        rollout.advance(r, self.user)
        self.assertEqual(r.stage, "FULL")
        self.assertEqual(rollout.size_multiplier(4, r)["multiplier"], 0.5)
        self.assertEqual(rollout.size_multiplier(5, r)["multiplier"], 1.0)
        out = rollout.weekly_review(r, "2026-W49", 0.2, self.user)
        out = rollout.weekly_review(r, "2026-W50", -0.1, self.user)
        self.assertFalse(out["rolledBack"])
        out = rollout.weekly_review(r, "2026-W51", -0.3, self.user)
        self.assertTrue(out["rolledBack"] and out["restored"] == "trend-v2")
        r.refresh_from_db()
        prev.refresh_from_db()
        self.assertEqual((r.stage, r.is_current, prev.is_current), ("ROLLED_BACK", False, True))
        self.assertIsNone(rollout.current("trend-v3"))

    def test_expectancy_outside_ci_and_breaches_block_advance(self):
        r = rollout.create("x", 0.004, 0.001, 0.009, user=self.user)
        for i in range(5):
            rollout.record_session(r, self.today - timedelta(days=i), [0.02])
        self.assertIn("outside 90% CI", rollout.gate(r)["reasons"][0])
        r.trade_returns = [0.004] * 5
        rollout.record_session(r, self.today - timedelta(days=9), gate_breach=True)
        self.assertIn("gate breach", rollout.gate(r)["reasons"][0])

    def test_anti_catastrophic_forgetting(self):
        r = rollout.create("retrain-1", 0.006, 0.002, 0.01, prior_regime_metrics={"sharpe": 0.4, "expectancy": 0.001}, prior_regime_thresholds={"sharpe": 0.8, "expectancy": 0.002}, user=self.user)
        self.assertEqual((r.stage, r.is_current, r.prior_regime_check["passed"]), ("REJECTED", False, False))
        ok = rollout.create("retrain-2", 0.006, 0.002, 0.01, prior_regime_metrics={"sharpe": 1.1, "expectancy": 0.003}, prior_regime_thresholds={"sharpe": 0.8, "expectancy": 0.002}, user=self.user)
        self.assertEqual(ok.stage, "SHADOW")
        missing = rollout.create("retrain-3", 0.006, 0.002, 0.01, prior_regime_metrics=None, prior_regime_thresholds={"sharpe": 0.8}, user=self.user)
        self.assertEqual(missing.stage, "REJECTED")


# --------------------------------------------------------------------------- audit chain, config, API
class AuditAndApiTests(FnoBase):
    def test_chain_detects_tampering_and_rows_are_immutable(self):
        a = xaudit.record("SIGNAL", "r1", registration=self.reg, symbol="X", data={"k": 1})
        b = xaudit.record("VETO", "r1", registration=self.reg, veto_code="V07_STRIKE_OI", reason="x")
        self.assertEqual((b.prev_hash, xaudit.verify_chain()["ok"]), (a.hash, True))
        with self.assertRaises(RuntimeError):
            a.reason = "edited"
            a.save()
        with self.assertRaises(RuntimeError):
            b.delete()
        ExecutionRecord.objects.filter(pk=a.pk).update(reason="edited behind the ORM")
        v = xaudit.verify_chain()
        self.assertEqual((v["ok"], v["brokenAt"]), (False, a.pk))

    def test_config_changes_need_named_approval(self):
        cfg = FnoConfig.get()
        with self.assertRaises(ValueError):
            cfg.apply_change({"risk_per_trade_pct": 0.4}, approved_by=self.user, note="")
        plain = User.objects.create_user("u@example.com", PASSWORD)
        with self.assertRaises(PermissionError):
            cfg.apply_change({"risk_per_trade_pct": 0.4}, approved_by=plain, note="x")
        ch = cfg.apply_change({"risk_per_trade_pct": 0.4}, approved_by=self.user, note="risk owner lowered budget")
        self.assertEqual((ch.before, ch.after, FnoConfig.get().risk_per_trade_pct), ({"risk_per_trade_pct": 0.5}, {"risk_per_trade_pct": 0.4}, 0.4))
        # Types are validated: strings from a form are coerced, garbage and negatives are refused, unknown keys too.
        cfg.apply_change({"data_staleness_limit_sec": "12", "expiry_force_close_time": "14:20", "vix_bands": {"TRENDING": 22, "default": 20}}, approved_by=self.user, note="t")
        cfg = FnoConfig.get()
        self.assertEqual((cfg.data_staleness_limit_sec, cfg.expiry_force_close_time, cfg.vix_bands["TRENDING"]), (12, time(14, 20), 22))
        for bad in ({"risk_per_trade_pct": "abc"}, {"risk_per_trade_pct": -1}, {"vix_bands": [1, 2]}, {"expiry_force_close_time": "later"}, {"ops_cap": 50}):
            with self.assertRaises(ValueError, msg=str(bad)):
                cfg.apply_change(bad, approved_by=self.user, note="t")
        # The risk owner is set by admin email through the same approved-change path; non-admins are refused.
        with self.assertRaises(ValueError):
            cfg.apply_change({"riskOwner": plain.email}, approved_by=self.user, note="name owner")
        ch = cfg.apply_change({"riskOwner": self.user.email.upper()}, approved_by=self.user, note="name owner")
        self.assertEqual((ch.before, ch.after, FnoConfig.get().risk_owner_id), ({"riskOwner": None}, {"riskOwner": self.user.email}, self.user.pk))
        cfg.apply_change({"riskOwner": None}, approved_by=self.user, note="clear owner")
        self.assertIsNone(FnoConfig.get().risk_owner_id)

    def test_api_config_sets_risk_owner_and_contracts_accept_csv(self):
        r = self.client.put("/api/v1/fno/config", {"changes": {"riskOwner": self.user.email}, "note": "risk owner named"}, format="json")
        self.assertEqual((r.status_code, r.json()["config"]["riskOwner"]), (200, self.user.email), r.content)
        self.assertTrue(any(i["key"] == "risk_owner" and i["ok"] for i in self.client.get("/api/v1/fno/status").json()["signoff"]["items"]))
        r = self.client.get("/api/v1/fno/config")
        self.assertEqual(r.json()["changes"][0]["after"], {"riskOwner": self.user.email})
        expiry = (self.now + timedelta(days=20)).date().isoformat()
        csv_text = ("instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
                    f"1,2,FINNIFTYTESTFUT,FINNIFTY,0,{expiry},0,0.05,60,FUT,NFO-FUT,NFO\n"
                    "3,4,BADROW,FINNIFTY,0,,0,0.05,60,FUT,NFO-FUT,NFO\n")
        r = self.client.post("/api/v1/fno/contracts", {"csv": csv_text, "source": "kite"}, format="json")
        self.assertEqual((r.status_code, r.json()), (200, {"created": 1, "updated": 0, "skipped": 1}), r.content)
        self.assertEqual(Contract.objects.filter(underlying="FINNIFTY").count(), 1)
        self.assertEqual(self.client.post("/api/v1/fno/contracts", {}, format="json").status_code, 400)

    def test_api_status_permissions_and_killswitch(self):
        r = self.client.get("/api/v1/fno/status")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["opsCap"]["cap"], body["killSwitch"]["global"]["triggered"], len(body["vetoes"]) >= 10), (9, False, True))
        plain = APIClient()
        pr = plain.post("/api/v1/auth/register", {"email": "p@example.com", "password": PASSWORD, "acceptPrivacy": True}, format="json")
        plain.credentials(HTTP_AUTHORIZATION=f"Bearer {pr.json()['access']}")
        self.assertEqual(plain.post("/api/v1/fno/killswitch", {"action": "trigger"}, format="json").status_code, 403)
        self.assertEqual(plain.put("/api/v1/fno/config", {"changes": {"risk_per_trade_pct": 5}, "note": "x"}, format="json").status_code, 403)
        with mock.patch("apps.fno.killswitch.adapter_for", return_value=FakeAdapter()):
            r = self.client.post("/api/v1/fno/killswitch", {"action": "trigger", "registrationId": self.reg.pk, "reason": "manual halt"}, format="json")
        self.assertEqual((r.status_code, r.json()["switch"]["triggered"]), (200, True))
        r = self.client.post("/api/v1/fno/killswitch", {"action": "reset", "registrationId": self.reg.pk}, format="json")
        self.assertEqual(r.status_code, 422)
        r = self.client.post("/api/v1/fno/killswitch", {"action": "reset", "registrationId": self.reg.pk, "note": "cause fixed"}, format="json")
        self.assertEqual((r.status_code, r.json()["switch"]["triggered"]), (200, False))
        r = self.client.put("/api/v1/fno/config", {"changes": {"daily_loss_limit_pct": 1.0}}, format="json")
        self.assertEqual(r.status_code, 422)
        r = self.client.put("/api/v1/fno/config", {"changes": {"daily_loss_limit_pct": 1.0}, "note": "tighter"}, format="json")
        self.assertEqual((r.status_code, r.json()["config"]["daily_loss_limit_pct"]), (200, 1.0))

    def test_api_evaluate_and_records(self):
        self.conn.status = "CONNECTED"
        self.conn.save()
        sig = {"underlying": "NIFTY", "direction": "LONG", "legs": [{"symbol": self.fut.symbol, "side": "BUY"}], "entry": 24050, "stop": 24010, "target": 24130, "prob": 0.62, "regime": "TRENDING",
               "regimeConf": 0.7, "metaViable": True, "metaNetExpected": 1500, "modelVersion": "trend-v3", "signalTs": self.now.isoformat(), "vix": 14, "instrumentClass": "index_futures",
               "micro": {"asOf": timezone.now().isoformat(), "spot": 24050, "callOiAbove": {"strike": 24100, "oi": 1000000, "oiSessionOpen": 1000000}, "breadthAdvPct": 70, "divergenceScore": 0.1}}
        r = self.client.post("/api/v1/fno/evaluate", {"registrationId": self.reg.pk, "signal": sig}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual((body["released"], body["veto"], body["mode"], len(body["steps"])), (False, None, "dry_run", 6))
        self.assertEqual(body["margin"]["source"], "estimate")
        rec = self.client.get("/api/v1/fno/records", {"orderRef": body["orderRef"]}).json()
        self.assertEqual([x["stage"] for x in rec["results"]], ["SIGNAL", "SHADOW"])
        self.assertTrue(self.client.get("/api/v1/fno/records/verify").json()["ok"])
        r = self.client.post("/api/v1/fno/submit", {"registrationId": self.reg.pk, "signal": sig, "confirm": True}, format="json")
        self.assertEqual((r.status_code, r.json()["veto"]), (422, "S06_ROLLOUT_STAGE"))

    def test_phase_flow_requires_gates_and_signoffs(self):
        from . import phases
        r = self.client.get("/api/v1/fno/phases")
        self.assertEqual((r.status_code, r.json()["phase"]), (200, 0))
        chk = r.json()["canAdvance"]
        self.assertFalse(chk["ok"])
        self.assertTrue(any("data contract" in m.lower() or "option-chain" in m.lower() for m in chk["missing"]))
        auto = {g["key"]: g["passed"] for p in r.json()["phases"] for g in p["gates"] if p["phase"] == 0}
        self.assertEqual((auto["static_ip"], auto["oauth_2fa"], auto["algo_id"], auto["hosting"]), (True, True, True, True))
        r = self.client.post("/api/v1/fno/phases", {"action": "gate", "phase": 0, "key": "data_contract", "evidence": {"vendor": "x", "contract": "C-1"}}, format="json")
        self.assertEqual(r.status_code, 200)
        self.client.post("/api/v1/fno/phases", {"action": "gate", "phase": 0, "key": "pit_reconciliation", "evidence": {"sessions": 30}}, format="json")
        r = self.client.post("/api/v1/fno/phases", {"action": "advance"}, format="json")
        self.assertEqual(r.status_code, 422)   # no sign-offs
        self.client.post("/api/v1/fno/phases", {"action": "signoff", "phase": 0, "kind": "exit", "note": "ok"}, format="json")
        self.client.post("/api/v1/fno/phases", {"action": "signoff", "phase": 1, "kind": "entry", "note": "ok"}, format="json")
        r = self.client.post("/api/v1/fno/phases", {"action": "advance"}, format="json")
        self.assertEqual((r.status_code, r.json()["phase"]), (200, 1), r.content)
        self.assertFalse(KillSwitchDrill.objects.exists())
        self.assertIn("kill-switch drill", " ".join(phases.can_advance()["missing"]).lower())
