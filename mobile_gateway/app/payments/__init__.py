"""Payment provider adapters and the registry the payments router (and Reconciliation) use.

    from app.payments import provider, CHANNELS
    p = provider("card")                      # adapter for the channel, built from env on first use
    lines = await p.list_transactions("2026-12-01", "2026-12-07")   # may raise NotSupported

Mode per channel: PAYMENTS_<CHANNEL>_MODE = mock (default) | sandbox | live.
PAYMENTS_REQUIRE_LIVE=true (production) refuses to start a channel in mock or sandbox mode.
"""

from __future__ import annotations

from .base import (CallbackRejected, IntentView, NotSupported, Provider, ProviderError, ProviderStatus,  # noqa: F401
                   TxnLine, env, mask, mode_for)

CHANNELS = ("mtn", "airtel", "card", "bank")

_providers: dict[str, Provider] = {}


def build(channel: str) -> Provider:
    mode = mode_for(channel)
    if env("PAYMENTS_REQUIRE_LIVE").lower() == "true" and mode != "live":
        raise RuntimeError(f"PAYMENTS_REQUIRE_LIVE=true but PAYMENTS_{channel.upper()}_MODE={mode}")
    if mode == "mock":
        from .mock import MockProvider
        return MockProvider(channel)
    if channel == "mtn":
        from .mtn import MtnProvider
        return MtnProvider(mode)
    if channel == "airtel":
        from .airtel import AirtelProvider
        return AirtelProvider(mode)
    if channel == "card":
        from .card import build_card_provider
        return build_card_provider(mode)
    if channel == "bank":
        from .bank import BankTransferProvider
        return BankTransferProvider(mode)
    raise KeyError(channel)


def enabled_channels() -> list[str]:
    """PAYMENTS_CHANNELS (comma list, default all four) — channels members may choose."""
    raw = env("PAYMENTS_CHANNELS", ",".join(CHANNELS))
    return [c for c in (x.strip().lower() for x in raw.split(",")) if c in CHANNELS]


def provider(channel: str) -> Provider:
    if channel not in CHANNELS:
        raise KeyError(channel)
    if channel not in _providers:
        _providers[channel] = build(channel)
    return _providers[channel]


def adapters() -> dict[str, Provider]:
    """Reconciliation's provider pulls: {channel: adapter} for every enabled channel that builds.
    A channel whose configuration is incomplete (or refused by PAYMENTS_REQUIRE_LIVE) is skipped."""
    out: dict[str, Provider] = {}
    for ch in enabled_channels():
        try:
            out[ch] = provider(ch)
        except Exception:  # noqa: BLE001 - a misconfigured channel must not stop the others
            continue
    return out


def set_provider(channel: str, p: Provider) -> None:
    """Tests and demos: replace the adapter for a channel."""
    _providers[channel] = p


def reset() -> None:
    _providers.clear()
