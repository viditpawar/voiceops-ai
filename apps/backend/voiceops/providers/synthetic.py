"""Synthetic provider: the generic ``voiceops.event/v1`` format, emitted by the built-in
simulator. Differences from the generic adapter:

* events are flagged ``is_synthetic`` (the dashboard shows a synthetic-data badge),
* all values are labelled ``synthetic`` provenance (costs use fictional pricing),
* fault-injection ``simulation`` directives are honoured, but only when the
  simulation lab is enabled (never by default in production).
"""

from __future__ import annotations

from voiceops.domain.events import Provenance, SimulationDirective
from voiceops.providers.generic import GenericWebhook, GenericWebhookProvider, sign

__all__ = ["SyntheticProvider", "sign"]


class SyntheticProvider(GenericWebhookProvider):
    name = "synthetic"
    is_synthetic = True
    provenance_label: Provenance = "synthetic"

    def __init__(self, secret: str, tolerance_seconds: int = 300, honor_simulation: bool = True) -> None:
        super().__init__(secret=secret, tolerance_seconds=tolerance_seconds)
        self._honor_simulation = honor_simulation

    def simulation_directive(self, hook: GenericWebhook) -> SimulationDirective | None:
        return hook.simulation if self._honor_simulation else None
