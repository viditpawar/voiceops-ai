from __future__ import annotations

from voiceops.config import Settings
from voiceops.providers.base import BaseVoiceProvider
from voiceops.providers.retell import RetellProvider
from voiceops.providers.synthetic import SyntheticProvider


def build_providers(settings: Settings) -> dict[str, BaseVoiceProvider]:
    providers: dict[str, BaseVoiceProvider] = {
        # Always registered so unconfigured requests get an explicit 503 rather than a 404.
        "retell": RetellProvider(
            api_key=settings.retell_api_key.get_secret_value() if settings.retell_api_key else None,
            tolerance_seconds=settings.webhook_signature_tolerance_seconds,
            allowed_ips=settings.retell_ip_allowlist,
        ),
    }
    if settings.synthetic_provider_enabled:
        providers["synthetic"] = SyntheticProvider(
            secret=settings.synthetic_webhook_secret.get_secret_value(),
            tolerance_seconds=settings.webhook_signature_tolerance_seconds,
            honor_simulation=settings.simulation_allowed,
        )
    return providers
