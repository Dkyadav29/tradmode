"""Quant lab tests. Synthetic bars are built inside the test database only."""

import math
import random
import statistics
from datetime import date, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.marketdata.models import DailyBar, Instrument

from . import features as F
from . import metrics as M
from . import stats as S
from .backtest import CostModel, simulate_symbol, slip_series
from .data import Series
from .decision import tick_round
from .models import Decision, Experiment, ResearchRun, StrategyVersion
from .strategies import FAMILIES, Ctx, all_candidates, describe, free_parameters, generate, spec_hash

PASSWORD = "Correct-Horse-42"


def synth(n=900, seed=1, drift=0.0004, vol=0.015, start=date(2021, 1, 4)) -> Series:
    rng = random.Random(seed)
    s = Series("SYN", "Synthetic", "Test", "ACTIVE", 0.05, 1)
    px, d = 100.0, start
    for _ in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        o = px * (1 + rng.gauss(0, vol / 3))
        c = o * (1 + rng.gauss(drift, vol))
        s.dates.append(d)
        s.o.append(o)
        s.h.append(max(o, c) * (1 + abs(rng.gauss(0, vol / 2))))
        s.l.append(min(o, c) * (1 - abs(rng.gauss(0, vol / 2))))
        s.c.append(c)
        s.v.append(1_000_000)
        px, d = c, d + timedelta(days=1)
    return s


def prefix(s: Series, k: int) -> Series:
    return Series(s.symbol, s.name, s.sector, s.status, s.tick, s.lot, s.dates[:k], s.o[:k], s.h[:k], s.l[:k], s.c[:k], s.v[:k])


def _bars(symbol: str, logc: list[float], rng: random.Random, start=date(2021, 1, 4), sector="Test") -> Series:
    s = Series(symbol, symbol, sector, "ACTIVE", 0.05, 1)
    d, prev = start, math.exp(logc[0])
    for lc in logc:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        c = math.exp(lc)
        o = prev * (1 + rng.gauss(0, 0.002))
        s.dates.append(d)
        s.o.append(o)
        s.h.append(max(o, c) * (1 + abs(rng.gauss(0, 0.004))))
        s.l.append(min(o, c) * (1 - abs(rng.gauss(0, 0.004))))
        s.c.append(c)
        s.v.append(1_000_000)
        prev, d = c, d + timedelta(days=1)
    return s


def coint_pair(n=900, seed=21) -> tuple[Series, Series, Series, float]:
    """A: a random walk; B: cointegrated with A (log B = 0.5·log A + 1 + AR(1) noise, so A ≈ 2·log B); C: unrelated."""
    rng = random.Random(seed)
    la, lc, e = [math.log(100.0)], [math.log(50.0)], 0.0
    lb = []
    for _ in range(n):
        la.append(la[-1] + rng.gauss(0, 0.012))
        lc.append(lc[-1] + rng.gauss(0, 0.012))
    for x in la:
        e = 0.7 * e + rng.gauss(0, 0.01)
        lb.append(0.5 * x + 1 + e)
    return _bars("AAA", la, rng), _bars("BBB", lb, rng), _bars("CCC", lc[: len(la)], rng), 2.0


class FeatureTests(SimpleTestCase):
    def test_prior_high_excludes_current_bar(self):
        h = [1, 5, 2, 3, 9, 1]
        self.assertEqual(F.prior_high(h, 2), [None, None, 5, 5, 3, 9])
        self.assertEqual(F.prior_low([3, 1, 4, 1, 5], 2), [None, None, 1, 1, 1])

    def test_indicators_are_causal(self):
        s = synth(400)
        for fn in (lambda c: F.sma(c, 20), lambda c: F.ema(c, 20), lambda c: F.rsi(c, 14), lambda c: F.zscore(c, 20)):
            full, part = fn(s.c), fn(s.c[:250])
            self.assertEqual(full[:250], part)

    def test_tick_rounding(self):
        self.assertEqual(tick_round(101.23, 0.05, "down"), 101.2)
        self.assertEqual(tick_round(101.21, 0.05, "up"), 101.25)
        self.assertEqual(tick_round(101.2, 0.05, "up"), 101.2)


class BacktestTests(SimpleTestCase):
    costs = CostModel(0.0012, 0.0012)

    def test_no_lookahead_in_simulation(self):
        """Results up to bar k must not change when later bars are appended."""
        s = synth(900, seed=7)
        for fam in ("donchian", "zrev", "ma_cross", "squeeze"):
            spec = next(c for c in all_candidates() if c["family"] == fam and c["overlay"]["stop_atr"] == 2.0 and c["overlay"]["regime"] == "none")
            full = simulate_symbol(Ctx(s), spec, self.costs, {}, slip_series(s))
            p = prefix(s, 600)
            part = simulate_symbol(Ctx(p), spec, self.costs, {}, slip_series(p))
            for d, r in part.rets.items():
                self.assertAlmostEqual(full.rets[d], r, places=12, msg=f"{fam} {d}")

    def test_gap_through_stop_fills_at_open(self):
        s = synth(400, seed=3, vol=0.01)
        spec = {"family": "donchian", "params": {"entry_n": 20, "exit_n": 10}, "overlay": {"regime": "none", "stop_atr": 2.0, "max_hold": 0}}
        r = simulate_symbol(Ctx(s), spec, self.costs, {}, slip_series(s))
        stops = [t for t in r.trades if t.reason in ("stop", "gap-stop")]
        for t in stops:
            i = s.dates.index(t.exit_date)
            self.assertLessEqual(t.exit, max(s.o[i], 0) + 1e-9)
        for t in r.trades:
            if t.reason != "open":
                self.assertLess(t.net_ret, t.gross_ret)  # costs always reduce the return

    def test_pair_rev_is_causal_and_silent_without_partner(self):
        a, b, _, beta = coint_pair()
        spec = {"family": "pair_rev", "params": {"n": 20, "k": 1.5}, "overlay": {"regime": "none", "stop_atr": 0, "max_hold": 0}}
        x = Ctx(a)
        x.partner = (b, beta)
        full = simulate_symbol(x, spec, self.costs, {}, slip_series(a))
        self.assertGreater(len([t for t in full.trades if t.reason != "open"]), 3)
        pa = prefix(a, 600)
        xp = Ctx(pa)
        xp.partner = (b, beta)  # the partner series runs past the cut-off: only closes on or before each bar may be used
        part = simulate_symbol(xp, spec, self.costs, {}, slip_series(pa))
        for d, r in part.rets.items():
            self.assertAlmostEqual(full.rets[d], r, places=12, msg=str(d))
        self.assertEqual(simulate_symbol(Ctx(a), spec, self.costs, {}, slip_series(a)).trades, [])

    def test_partial_fill_when_illiquid(self):
        s = synth(400, seed=5)
        s.v = [50.0] * len(s)  # ~₹5k traded per day vs ₹1L order -> below the minimum fill
        spec = {"family": "donchian", "params": {"entry_n": 20, "exit_n": 10}, "overlay": {"regime": "none", "stop_atr": 0, "max_hold": 0}}
        r = simulate_symbol(Ctx(s), spec, self.costs, {}, slip_series(s))
        self.assertEqual(r.trades, [])


class MetricsTests(SimpleTestCase):
    def test_wilson_and_brier(self):
        lo, hi = M.wilson(50, 100)
        self.assertTrue(0.39 < lo < 0.41 and 0.59 < hi < 0.61)
        b = M.brier([(0.8, 1), (0.2, 0), (0.6, 1), (0.4, 0)])
        self.assertAlmostEqual(b["brier"], (0.04 + 0.04 + 0.16 + 0.16) / 4)
        self.assertGreater(b["skill"], 0)

    def test_deflated_sharpe_rises_with_trials(self):
        self.assertLess(M.expected_max_sharpe(10, 0.001), M.expected_max_sharpe(1000, 0.001))
        rng = random.Random(4)
        st = M.return_stats([rng.gauss(0.0008, 0.01) for _ in range(500)])
        self.assertGreater(st["sharpe"], 0)
        self.assertGreater(M.psr(st["srPerPeriod"], 500, 0, 3, 0), M.psr(st["srPerPeriod"], 500, 0, 3, M.expected_max_sharpe(1000, 0.002)))

    def test_drawdown_duration_matches_chan_definition(self):
        rets = [0.10, -0.05, -0.05, 0.20, -0.01, 0.0, 0.05]
        dd = M.drawdown_stats(rets)
        self.assertEqual(dd["maxDrawdownDuration"], 2)
        self.assertAlmostEqual(dd["maxDrawdown"], 0.95 * 0.95 - 1, places=9)
        self.assertEqual(M.return_stats(rets)["maxDrawdownDuration"], 2)
        self.assertEqual(M.drawdown_stats([0.01] * 5)["maxDrawdownDuration"], 0)

    def test_kelly_matches_chan_examples(self):
        # Example 6.2: SPY mean excess return 7.231%, sd 16.91%, rf 4% -> f* = 2.528, levered g = 13.14%, unlevered g = 9.8%
        m, s = 0.07231, 0.1691
        f = M.kelly_leverage(m, s * s)
        self.assertAlmostEqual(f, 2.528, places=2)
        self.assertAlmostEqual(M.growth_rate(f, m, s * s, 0.04), 0.1314, places=3)
        self.assertAlmostEqual(M.growth_rate(1.0, m, s * s, 0.04), 0.098, places=3)
        # Example 6.3: three ETFs -> F* = C^-1 M = (1.29, 1.17, -1.49), g = 15.29%, S = 0.4751
        Mv = [0.1396, 0.0294, -0.0073]
        C = [[0.1109, 0.0200, 0.0183], [0.0200, 0.0372, 0.0269], [0.0183, 0.0269, 0.0420]]
        a = M.kelly_allocation_from_moments(Mv, C, rf=0.04)
        for got, want in zip(a["kelly"], [1.2919, 1.1723, -1.4882]):
            self.assertAlmostEqual(got, want, delta=0.01)
        self.assertAlmostEqual(a["growthRate"], 0.1529, places=3)
        self.assertAlmostEqual(a["sharpe"], 0.4751, places=3)
        capped = M.kelly_allocation_from_moments(Mv, C, rf=0.04, max_leverage=1.0)
        self.assertAlmostEqual(sum(abs(f) for f in capped["scaled"]), 1.0, places=6)
        self.assertAlmostEqual(M.leverage_cap(-0.2047, 0.20), 0.977, places=3)  # Black Monday example: leverage about 1

    def test_kelly_allocation_from_daily_returns(self):
        rng = random.Random(9)
        d0 = date(2024, 1, 1)
        a = {d0 + timedelta(days=i): rng.gauss(0.001, 0.01) for i in range(300)}
        b = {d0 + timedelta(days=i): rng.gauss(0.0005, 0.02) for i in range(300)}
        out = M.kelly_allocation({"A": a, "B": b}, max_leverage=1.0)
        self.assertEqual(out["commonDays"], 300)
        self.assertEqual(len(out["kelly"]), 2)
        self.assertLessEqual(sum(abs(f) for f in out["scaled"]), 1.0 + 1e-9)
        self.assertIn("note", M.kelly_allocation({"A": dict(list(a.items())[:10])}))

    def test_information_ratio_and_trade_kelly(self):
        rets = [0.01, -0.005, 0.02, 0.0, 0.01]
        bench = [0.005, -0.005, 0.01, 0.0, 0.0]
        self.assertGreater(M.information_ratio(rets, bench), 0)
        self.assertIsNone(M.information_ratio(rets, rets))
        r = [0.05, -0.02, 0.03, -0.01, 0.04, 0.02, -0.03, 0.06, 0.01, -0.02]
        ts = M.trade_stats([{"netRet": x, "reason": "rule", "bars": 5} for x in r])
        self.assertAlmostEqual(ts["kellyFraction"], statistics.mean(r) / statistics.variance(r))
        self.assertAlmostEqual(ts["kellyHalf"], ts["kellyFraction"] / 2)
        self.assertEqual(ts["worstTrade"], -0.03)
        losers = M.trade_stats([{"netRet": x, "reason": "stop", "bars": 3} for x in [-0.01, -0.02] * 6])
        self.assertLess(losers["kellyFraction"], 0)

    def test_describe_cautions_and_free_parameters(self):
        spec = {"family": "zrev", "params": {"n": 20, "k": 2.0, "trend_filter": 1}, "overlay": {"regime": "bench_up", "stop_atr": 2.0, "max_hold": 0}}
        self.assertEqual(free_parameters(spec), 5)
        d = describe(spec)
        self.assertEqual(d["freeParameters"], 5)
        self.assertTrue(any("stop-loss" in c.lower() for c in d["cautions"]))
        spec2 = {"family": "donchian", "params": {"entry_n": 20, "exit_n": 10}, "overlay": {"regime": "none", "stop_atr": 0, "max_hold": 0}}
        self.assertEqual(free_parameters(spec2), 2)
        self.assertIn("pair_rev", FAMILIES)

    def test_generator_skips_tested(self):
        allc = all_candidates()
        tested = {spec_hash(c) for c in allc[:100]}
        picked = generate(50, 1, tested)
        self.assertEqual(len(picked), 50)
        self.assertFalse(tested & {spec_hash(c) for c in picked})
        self.assertGreaterEqual(len({c["family"] for c in picked}), len(FAMILIES) - 1)


class StatsTests(SimpleTestCase):
    def test_half_life_of_ar1(self):
        rng = random.Random(2)
        z, phi = [0.0], 0.9
        for _ in range(3000):
            z.append(phi * z[-1] + rng.gauss(0, 1))
        hl = S.ou_half_life(z)
        self.assertTrue(5.5 < hl < 8.5, hl)  # ln 2 / (1 - 0.9) = 6.9 sessions
        rw = [0.0]
        for _ in range(500):
            rw.append(rw[-1] + rng.gauss(0, 1))
        hl_rw = S.ou_half_life(rw)
        self.assertTrue(hl_rw is None or hl_rw > 20, hl_rw)  # finite-sample bias gives a random walk a large but finite half-life
        self.assertIsNone(S.ou_half_life([1.0, 2.0]))

    def test_adf_separates_stationary_from_random_walk(self):
        rng = random.Random(5)
        stat, rw = [0.0], [0.0]
        for _ in range(1000):
            stat.append(0.8 * stat[-1] + rng.gauss(0, 1))
            rw.append(rw[-1] + rng.gauss(0, 1))
        a = S.adf(stat)
        self.assertTrue(a["stationary"], a)
        self.assertLess(a["tstat"], -5)
        self.assertFalse(S.adf(rw)["stationary"], S.adf(rw))
        self.assertIsNone(S.adf([1.0] * 10))

    def test_cointegration_recovers_hedge_ratio_and_half_life(self):
        a, b, c, beta = coint_pair()
        la, lb, lc = [math.log(v) for v in a.c], [math.log(v) for v in b.c], [math.log(v) for v in c.c]
        r = S.cointegration(la, lb)
        self.assertTrue(r["cointegrated"], r)
        self.assertAlmostEqual(r["beta"], beta, delta=0.1)
        self.assertTrue(1 < r["halfLife"] < 6, r["halfLife"])  # noise AR(1) phi = 0.7 -> ln 2 / 0.3 = 2.3 sessions
        self.assertFalse(S.cointegration(la, lc)["cointegrated"])

    def test_best_partner_and_spread_are_causal(self):
        a, b, c, beta = coint_pair()
        best = S.best_partner(a, [b, c])
        self.assertEqual(best["symbol"], "BBB")
        self.assertAlmostEqual(best["beta"], beta, delta=0.1)
        self.assertIsNone(S.best_partner(a, [c]))
        sp_full = S.spread_series(a, b, best["beta"])
        sp_part = S.spread_series(prefix(a, 500), b, best["beta"])
        self.assertEqual(sp_full[:500], sp_part)
        # a partner that starts later leaves the early bars undefined, never filled from the future
        late = prefix(b, len(b))
        late.dates, late.c = late.dates[100:], late.c[100:]
        sp_late = S.spread_series(a, late, best["beta"])
        self.assertTrue(all(v is None for v in sp_late[:100]) and sp_late[100] is not None)


def make_market(days=700, stale_days=0):
    """Bars ending exactly on the last completed session (minus stale_days calendar days)."""
    from .data import last_completed_session

    bench = Instrument.objects.create(symbol="NIFTY50", name="NIFTY 50", kind="INDEX", is_benchmark=True)
    stock = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ", sector="Industrials")
    end = last_completed_session("IN") - timedelta(days=stale_days)
    start = end
    k = 1
    while k < days:
        start -= timedelta(days=1)
        if start.weekday() < 5:
            k += 1
    s = synth(days, seed=11, start=start)
    rows = []
    for d, o, h, l, c in zip(s.dates, s.o, s.h, s.l, s.c):
        if d > end:
            continue
        rows.append(DailyBar(instrument=stock, date=d, open=o, high=h, low=l, close=c, volume=2_000_000))
        rows.append(DailyBar(instrument=bench, date=d, open=o * 200, high=h * 200, low=l * 200, close=c * 200, volume=0))
    DailyBar.objects.bulk_create(rows)
    return stock


@mock.patch("apps.marketdata.services.refresh_instrument", return_value=False)
class QuantApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        r = self.client.post("/api/v1/auth/register", {"email": "q@example.com", "password": PASSWORD, "name": "Q", "acceptPrivacy": True}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        self.user = User.objects.get(email="q@example.com")

    def tearDown(self):
        cache.clear()  # don't leak the cached holiday list into other apps' tests

    def test_wait_without_approved_strategy(self, _):
        make_market()
        r = self.client.get("/api/v1/quant/decision/ACME")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["signal"], "WAIT")
        self.assertIn("latencyMs", body)

    def test_buy_plan_has_every_field_and_respects_ticks(self, _):
        make_market()
        run = ResearchRun.objects.create(market="IN", seed=1, budget=1)
        spec = {"family": "donchian", "params": {"entry_n": 20, "exit_n": 10}, "overlay": {"regime": "none", "stop_atr": 2.0, "max_hold": 0}}
        ho = {"sharpe": 1.2, "trades": 80, "winRate": 0.55, "winRateCI": [0.44, 0.65], "profitFactor": 1.6, "expectancy": 0.012,
              "expectancyGross": 0.015, "avgBars": 9, "t1Samples": 80, "t1HitRate": 0.5, "psr": 0.97, "maxDrawdown": -0.08}
        e = Experiment(run=run, market="IN", spec_hash="b", family="donchian", spec=spec, status="VALIDATED", trial_number=1, metrics={"holdout": ho})
        e.save()
        sv = StrategyVersion.objects.create(market="IN", family="donchian", spec_hash="b", spec=spec, experiment=e, status="ACTIVE")
        vote = {"strategyId": sv.pk, "version": 1, "family": "donchian", "label": "Donchian breakout", "kind": "breakout", "allowed": True,
                "blockedBy": "", "signal": "BUY", "inPosition": False, "detail": "Entry rule fired", "holdout": ho, "spec": spec,
                "describe": {"exit": "Close below prior M-day low"}}
        with mock.patch("apps.quant.decision._votes", return_value=[vote]), mock.patch("apps.quant.regime.timeframes", return_value={"daily": 1, "weekly": 1, "monthly": 1, "agreement": 1, "conflict": False}):
            body = self.client.get("/api/v1/quant/decision/ACME").json()
        self.assertTrue(body["dataFreshness"]["ok"], body["dataFreshness"])
        self.assertEqual(body["signal"], "BUY", body.get("reasons"))
        for k in ("entryPrice", "stopLoss", "targets", "quantity", "capitalRequired", "maximumPlannedLoss", "expectedNetReward",
                  "modelConfidence", "historicalWinRate", "sampleSize", "signalExpiry", "invalidation", "orderType"):
            self.assertIn(k, body, k)
        self.assertLess(body["stopLoss"], body["entryPrice"])
        self.assertTrue(body["targets"][0] < body["targets"][1] < body["targets"][2])
        for px in [body["entryPrice"], body["stopLoss"], *body["targets"]]:
            self.assertAlmostEqual(round(px / 0.05) * 0.05, px, places=6)
        if body["signal"] == "BUY":
            self.assertGreater(body["quantity"], 0)
            self.assertLessEqual(body["maximumPlannedLoss"], body["sizing"]["equity"] * 0.005 + 1)  # 0.5% risk budget
            self.assertEqual(Decision.objects.filter(symbol="ACME", signal="BUY").count(), 1)

    def test_kelly_fraction_caps_or_blocks_size(self, _):
        make_market()
        run = ResearchRun.objects.create(market="IN", seed=1, budget=1)
        spec = {"family": "donchian", "params": {"entry_n": 20, "exit_n": 10}, "overlay": {"regime": "none", "stop_atr": 2.0, "max_hold": 0}}
        base_ho = {"sharpe": 1.2, "trades": 80, "winRate": 0.55, "winRateCI": [0.44, 0.65], "profitFactor": 1.6, "expectancy": 0.012,
                   "expectancyGross": 0.015, "avgBars": 9, "t1Samples": 80, "t1HitRate": 0.5, "psr": 0.97, "maxDrawdown": -0.08, "worstTrade": -0.06}
        tf = {"daily": 1, "weekly": 1, "monthly": 1, "agreement": 1, "conflict": False}

        def plan(kf):
            ho = {**base_ho, "kellyFraction": kf}
            e = Experiment(run=run, market="IN", spec_hash=f"k{kf}", family="donchian", spec=spec, status="VALIDATED", trial_number=1, metrics={"holdout": ho})
            e.save()
            sv = StrategyVersion.objects.create(market="IN", family="donchian", spec_hash=f"k{kf}", spec=spec, experiment=e, status="ACTIVE")
            vote = {"strategyId": sv.pk, "version": 1, "family": "donchian", "label": "Donchian breakout", "kind": "breakout", "allowed": True,
                    "blockedBy": "", "signal": "BUY", "inPosition": False, "detail": "Entry rule fired", "holdout": ho, "spec": spec, "describe": {"exit": "x"}}
            with mock.patch("apps.quant.decision._votes", return_value=[vote]), mock.patch("apps.quant.regime.timeframes", return_value=tf):
                body = self.client.get("/api/v1/quant/decision/ACME").json()
            StrategyVersion.objects.filter(pk=sv.pk).update(status="RETIRED")
            return body

        tiny = plan(0.004)  # half-Kelly 0.2% of equity: smaller than every other limit
        self.assertEqual(tiny["signal"], "BUY", tiny.get("reasons"))
        self.assertEqual(tiny["sizing"]["binding"], "kelly")
        self.assertAlmostEqual(tiny["sizing"]["kelly"]["fractionUsed"], 0.002)
        self.assertLessEqual(tiny["quantity"] * tiny["expectedExecutionPrice"], tiny["sizing"]["equity"] * 0.002 + tiny["expectedExecutionPrice"])
        neg = plan(-0.05)
        self.assertEqual(neg["signal"], "WAIT")
        self.assertTrue(any("Kelly fraction" in r for r in neg["reasons"]), neg["reasons"])

    def test_allocation_endpoint_and_kelly_fraction_setting(self, _):
        make_market()
        run = ResearchRun.objects.create(market="IN", seed=1, budget=1)
        rng = random.Random(3)
        d0 = date(2025, 1, 1)

        def active(h, fam, mu):
            rets = [[(d0 + timedelta(days=i)).isoformat(), round(rng.gauss(mu, 0.01), 6)] for i in range(200)]
            e = Experiment(run=run, market="IN", spec_hash=h, family=fam, spec={"family": fam, "params": {}, "overlay": {}}, status="VALIDATED", trial_number=1,
                           metrics={"holdout": {"sharpe": 1.0}, "holdoutRets": rets, "kelly": {"leverage": 2.0}})
            e.save()
            return StrategyVersion.objects.create(market="IN", family=fam, spec_hash=h, spec=e.spec, experiment=e, status="ACTIVE")

        active("a1", "donchian", 0.001)
        active("a2", "zrev", 0.0005)
        r = self.client.get("/api/v1/quant/allocation?market=IN")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(len(body["strategies"]), 2)
        self.assertEqual(body["allocation"]["commonDays"], 200)
        self.assertEqual(len(body["allocation"]["kelly"]), 2)
        self.assertLessEqual(sum(abs(f) for f in body["allocation"]["scaled"]), 1.0 + 1e-9)
        self.assertEqual(body["userKellyFraction"], 0.5)
        r = self.client.put("/api/v1/quant/risk", {"kelly_fraction": 0.25}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["kelly_fraction"], 0.25)
        self.assertEqual(self.client.put("/api/v1/quant/risk", {"kelly_fraction": 2}, format="json").status_code, 400)

    def test_backtests_api_and_evidence_hub(self, _):
        from .data import last_completed_session

        make_market()
        end = last_completed_session("IN")
        start = end - timedelta(days=730)
        body = {"symbols": ["acme", "ACME", "NOPE"], "spec": {"family": "donchian", "params": {"entry_n": 20, "exit_n": 10},
                "overlay": {"regime": "none", "stop_atr": 2.0, "max_hold": 0}}, "start": start.isoformat(), "end": end.isoformat(),
                "oosFraction": 0.3, "capital": 500000}
        r = self.client.post("/api/v1/quant/backtests?market=IN", body, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        bt = r.json()
        self.assertEqual(bt["family"], "donchian")
        self.assertEqual(bt["symbols"], ["ACME"])
        self.assertTrue(any("NOPE" in w for w in bt["result"]["warnings"]))
        self.assertEqual(bt["summary"]["checksTotal"], 9)
        res = bt["result"]
        self.assertEqual(res["sessions"]["total"], res["sessions"]["development"] + res["sessions"]["holdout"])
        self.assertGreaterEqual(res["equity"][0][0], start.isoformat())
        self.assertLessEqual(res["equity"][-1][0], end.isoformat())
        self.assertEqual(res["equity"][0][1], 500000.0)
        self.assertIn("sharpe", res["holdout"])
        self.assertIn("benchmark", res["holdout"])
        self.assertTrue(all(t["entryDate"] >= start.isoformat() for t in res["trades"]))
        # list (no full result), families offered, detail
        r = self.client.get("/api/v1/quant/backtests?market=IN")
        self.assertEqual(r.status_code, 200, r.content)
        lst = r.json()
        self.assertEqual(len(lst["results"]), 1)
        self.assertNotIn("result", lst["results"][0])
        self.assertTrue(lst["results"][0]["mine"])
        offered = {f["id"] for f in lst["families"]}
        self.assertIn("donchian", offered)
        self.assertFalse(offered & {"xs_mom", "ml_rank", "pair_rev"})
        r = self.client.get(f"/api/v1/quant/backtests/{bt['id']}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["result"]["sessions"], res["sessions"])
        # validation: universe families, bad parameter combinations and short windows are refused
        for bad in ({**body, "spec": {"family": "xs_mom", "params": {}, "overlay": {}}},
                    {**body, "spec": {"family": "ma_cross", "params": {"fast": 100, "slow": 50}, "overlay": {}}},
                    {**body, "end": (start + timedelta(days=100)).isoformat()}):
            self.assertEqual(self.client.post("/api/v1/quant/backtests?market=IN", bad, format="json").status_code, 422, bad["spec"])
        self.assertEqual(self.client.post("/api/v1/quant/backtests?market=IN", {**body, "symbols": []}, format="json").status_code, 400)
        # evidence hub: stored records from every module, browser-only modules listed as unstored, admin rows hidden
        r = self.client.get("/api/v1/quant/evidence?market=IN")
        self.assertEqual(r.status_code, 200, r.content)
        ev = r.json()
        ids = [row["id"] for row in ev["rows"]]
        for key in ("research", "strategies", "backtests", "decisions", "forecasts", "ml_studies"):
            self.assertIn(key, ids)
        self.assertNotIn("ai_monitor", ids)
        bt_row = next(row for row in ev["rows"] if row["id"] == "backtests")
        self.assertEqual(bt_row["records"], 1)
        self.assertTrue(all(row["stored"] for row in ev["rows"]))
        self.assertGreaterEqual(len(ev["unstored"]), 3)
        # another user cannot open or list my backtest
        other = APIClient()
        rr = other.post("/api/v1/auth/register", {"email": "o@example.com", "password": PASSWORD, "name": "O", "acceptPrivacy": True}, format="json")
        other.credentials(HTTP_AUTHORIZATION=f"Bearer {rr.json()['access']}")
        self.assertEqual(other.get(f"/api/v1/quant/backtests/{bt['id']}").status_code, 404)
        self.assertEqual(len(other.get("/api/v1/quant/backtests?market=IN").json()["results"]), 0)

    def test_stale_data_blocks_signals(self, _):
        make_market(stale_days=30)
        body = self.client.get("/api/v1/quant/decision/ACME").json()
        self.assertEqual(body["signal"], "WAIT")
        self.assertFalse(body["dataFreshness"]["ok"])

    def test_kill_switch(self, _):
        make_market()
        self.assertEqual(self.client.put("/api/v1/quant/risk", {"kill_switch": True}, format="json").status_code, 200)
        body = self.client.get("/api/v1/quant/decision/ACME").json()
        self.assertEqual(body["signal"], "WAIT")
        self.assertIn("Kill switch", body["reasons"][0])

    def test_only_admin_starts_research_and_approves(self, _):
        self.assertEqual(self.client.post("/api/v1/quant/runs", {"budget": 5}, format="json").status_code, 403)
        run = ResearchRun.objects.create(market="IN", seed=1, budget=1)
        e = Experiment(run=run, market="IN", spec_hash="x", family="donchian", spec={"family": "donchian", "params": {"entry_n": 20, "exit_n": 10}, "overlay": {}},
                       status="VALIDATED", trial_number=1, metrics={"holdout": {"sharpe": 1.0}})
        e.save()
        v = StrategyVersion.objects.create(market="IN", family="donchian", spec_hash="x", spec=e.spec, experiment=e)
        self.assertEqual(self.client.post(f"/api/v1/quant/strategies/{v.pk}/approve", {}, format="json").status_code, 403)
        self.user.is_staff = True
        self.user.save()
        r = self.client.post(f"/api/v1/quant/strategies/{v.pk}/approve", {}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "ACTIVE")
        # experiments are permanent
        with self.assertRaises(RuntimeError):
            e.delete()
        with self.assertRaises(RuntimeError):
            e.save()

    def test_research_run_end_to_end(self, _):
        make_market(days=800)
        from . import research

        run = research.start("IN", 6, seed=3, background=False)
        self.assertEqual(run.status, "DONE", run.log)
        self.assertEqual(Experiment.objects.filter(run=run).count(), run.summary["tested"])
        for e in Experiment.objects.filter(run=run):
            self.assertTrue(e.reasons)
            if e.status == "REJECTED":
                self.assertTrue(any(not g["pass"] for g in e.reasons))
        # a second run never re-tests the same candidates
        run2 = research.start("IN", 6, seed=3, background=False)
        h1 = set(Experiment.objects.filter(run=run).values_list("spec_hash", flat=True))
        h2 = set(Experiment.objects.filter(run=run2).values_list("spec_hash", flat=True))
        self.assertFalse(h1 & h2)


class BacktestServiceTests(TestCase):
    def test_normalise_spec_rules(self):
        from apps.core.exceptions import DomainError

        from .backtests import interactive_families, normalise_spec

        spec = normalise_spec({"family": "ma_cross", "params": {"fast": "20", "slow": 100.0}, "overlay": {"regime": "bench_up", "stop_atr": "2", "max_hold": 0}})
        self.assertEqual(spec["params"], {"fast": 20, "slow": 100})
        self.assertEqual(spec["overlay"], {"regime": "bench_up", "stop_atr": 2.0, "max_hold": 0})
        grid = FAMILIES["donchian"].grid
        self.assertEqual(normalise_spec({"family": "donchian"})["params"], {k: v[len(v) // 2] for k, v in grid.items()})  # grid defaults
        for bad in ({"family": "nope"}, {"family": "ml_rank"}, {"family": "pair_rev"}, {"family": "donchian", "params": {"entry_n": 10_000}},
                    {"family": "ma_cross", "params": {"fast": 100, "slow": 50}}, {"family": "donchian", "overlay": {"regime": "moon"}},
                    {"family": "donchian", "overlay": {"stop_atr": 50}}):
            with self.assertRaises(DomainError, msg=str(bad)):
                normalise_spec(bad)
        fams = interactive_families()
        self.assertTrue(all("defaults" in f and set(f["defaults"]) == set(f["grid"]) for f in fams))
        self.assertFalse({f["id"] for f in fams} & {"xs_mom", "ml_rank", "pair_rev"})
