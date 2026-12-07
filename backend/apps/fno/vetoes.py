"""Code-level veto catalogue (BRD §9). V01–V10 are the ten mandated vetoes, numbered as in the
BRD. S-codes are the supplementary rejections the BRD specifies elsewhere (§2.2 series check,
§3.3 risk limits, §4 steps 1 and 3, §7 rollout stage, §8 phase gates). Every rejection carries
one of these codes in its ExecutionRecord; nothing is rejected as a "generic failure"."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VetoCode:
    code: str
    brd: str
    label: str
    transient: bool = False  # one re-attempt after a cooldown is permitted (if the strategy's retry policy allows)


V01_KILL_SWITCH = VetoCode("V01_KILL_SWITCH", "§9.1", "Kill switch is in triggered state")
V02_OPS_CAP = VetoCode("V02_OPS_CAP", "§9.2", "Order would exceed 9 orders per second on NSE F&O", transient=True)
V03_MARGIN_SHORTFALL = VetoCode("V03_MARGIN_SHORTFALL", "§9.3", "Basket-margin API reports a total or cash-component shortfall")
V04_CASH_RATIO = VetoCode("V04_CASH_RATIO", "§9.4", "Post-trade cash ratio below 50% of required margin")
V05_EVENT_BLACKOUT = VetoCode("V05_EVENT_BLACKOUT", "§9.5", "Signal is inside an event blackout window without an active event strategy")
V06_LOT_SIZE = VetoCode("V06_LOT_SIZE", "§9.6", "Lot size does not match the NSE contract master for the selected series")
V07_STRIKE_OI = VetoCode("V07_STRIKE_OI", "§9.7", "Strike-level OI veto (Call OI rising above spot for a long / Put OI rising below spot against a short)")
V08_DIVERGENCE = VetoCode("V08_DIVERGENCE", "§9.8", "Futures positioning contradicts the cash thesis above the divergence threshold")
V09_ALGO_ID = VetoCode("V09_ALGO_ID", "§9.9", "Algo ID is missing or inactive")
V10_SESSION = VetoCode("V10_SESSION", "§9.10", "Static-IP session invalid or 2FA session expired")

S01_SIGNAL_GATE = VetoCode("S01_SIGNAL_GATE", "§4 step 1", "Regime confidence, directional probability or meta-model viability below threshold")
S02_VOLATILITY = VetoCode("S02_VOLATILITY", "§4 step 3", "Event-adjusted VIX outside the regime band")
S03_RISK_LIMIT = VetoCode("S03_RISK_LIMIT", "§3.3", "Risk budget, daily loss limit or portfolio heat cap breached")
S04_SERIES = VetoCode("S04_SERIES", "§2.2", "Contract is expired, non-tradable or not the front-week / front-month series")
S05_DATA_STALE = VetoCode("S05_DATA_STALE", "§8 phase 2", "Market-data snapshot older than the staleness limit")
S06_ROLLOUT_STAGE = VetoCode("S06_ROLLOUT_STAGE", "§7", "Model version is in shadow mode or rolled back: no orders")
S07_PHASE = VetoCode("S07_PHASE", "§8", "Deployment phase does not permit live orders")
S08_MARGIN_SOURCE = VetoCode("S08_MARGIN_SOURCE", "§3.2", "Broker basket-margin API unavailable or quote too old")
S09_RETRY_LIMIT = VetoCode("S09_RETRY_LIMIT", "§4 step 7", "Retry limit for this signal reached in the session")
S10_BREADTH = VetoCode("S10_BREADTH", "§4 step 2", "Breadth filter failed")
S11_NAKED_SHORT = VetoCode("S11_NAKED_SHORT", "§3.1", "Short option leg without a hedge at entry")
S12_LATENCY = VetoCode("S12_LATENCY", "§8 phase 2", "Signal-to-order latency above the limit")
S13_HOSTING = VetoCode("S13_HOSTING", "§1.1", "Registration is hosted on an independent VPS, not a broker-integrated environment")

ALL: dict[str, VetoCode] = {v.code: v for v in (
    V01_KILL_SWITCH, V02_OPS_CAP, V03_MARGIN_SHORTFALL, V04_CASH_RATIO, V05_EVENT_BLACKOUT, V06_LOT_SIZE, V07_STRIKE_OI,
    V08_DIVERGENCE, V09_ALGO_ID, V10_SESSION,
    S01_SIGNAL_GATE, S02_VOLATILITY, S03_RISK_LIMIT, S04_SERIES, S05_DATA_STALE, S06_ROLLOUT_STAGE, S07_PHASE, S08_MARGIN_SOURCE,
    S09_RETRY_LIMIT, S10_BREADTH, S11_NAKED_SHORT, S12_LATENCY, S13_HOSTING,
)}
MANDATED = [c for c in ALL if c.startswith("V")]


class Rejected(Exception):
    """Raised by any pipeline step or gateway check. Carries the veto code and the specific reason."""

    def __init__(self, veto: VetoCode, reason: str, data: dict | None = None):
        super().__init__(f"{veto.code}: {reason}")
        self.veto = veto
        self.code = veto.code
        self.reason = reason
        self.data = data or {}


def catalog() -> list[dict]:
    return [{"code": v.code, "brd": v.brd, "label": v.label, "transient": v.transient, "mandated": v.code.startswith("V")} for v in ALL.values()]
