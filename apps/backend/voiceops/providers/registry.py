"""Provider adapter registry. Adding a provider = implement ``BaseVoiceProvider`` and
register a factory here; nothing else in the pipeline is provider-aware."""

from __future__ import annotations

from collections.abc import Callable

from voiceops.config import Settings
from voiceops.providers.base import BaseVoiceProvider
from voiceops.providers.generic import GenericWebhookProvider
from voiceops.providers.retell import RetellProvider
from voiceops.providers.synthetic import SyntheticProvider


def _secret(value: object) -> str | None:
    return value.get_secret_value() if value is not None else None  # type: ignore[attr-defined]


FACTORIES: dict[str, Callable[[Settings], BaseVoiceProvider]] = {
    "synthetic": lambda s: SyntheticProvider(
        secret=s.synthetic_webhook_secret.get_secret_value(),
        tolerance_seconds=s.webhook_signature_tolerance_seconds,
        honor_simulation=s.simulation_allowed,
    ),
    "generic": lambda s: GenericWebhookProvider(
        secret=_secret(s.generic_webhook_secret), tolerance_seconds=s.webhook_signature_tolerance_seconds
    ),
    "retell": lambda s: RetellProvider(
        api_key=_secret(s.retell_api_key),
        tolerance_seconds=s.webhook_signature_tolerance_seconds,
        allowed_ips=s.retell_ip_allowlist,
    ),
}


def build_providers(settings: Settings) -> dict[str, BaseVoiceProvider]:
    unknown = settings.provider_names - FACTORIES.keys()
    if unknown:
        raise ValueError(f"Unknown providers in ENABLED_PROVIDERS: {sorted(unknown)}")
    return {name: FACTORIES[name](settings) for name in sorted(settings.provider_names)}
