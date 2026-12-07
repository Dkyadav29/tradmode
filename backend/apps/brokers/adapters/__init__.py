from .alpaca import AlpacaAdapter
from .base import BrokerAdapter, BrokerError, SessionExpired
from .dhan import DhanAdapter
from .upstox import UpstoxAdapter
from .zerodha import ZerodhaAdapter

ADAPTERS: dict[str, type[BrokerAdapter]] = {a.info.id: a for a in (ZerodhaAdapter, UpstoxAdapter, DhanAdapter, AlpacaAdapter)}


def adapter_for(connection) -> BrokerAdapter:
    cls = ADAPTERS.get(connection.broker)
    if cls is None:
        raise BrokerError(f"Unsupported broker '{connection.broker}'")
    return cls(connection.creds, connection.environment)


__all__ = ["ADAPTERS", "BrokerAdapter", "BrokerError", "SessionExpired", "adapter_for"]
