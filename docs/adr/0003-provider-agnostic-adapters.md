# 0003. Provider-agnostic core with adapters at the edge

**Status:** Accepted. Supersedes the original single-provider scope.

## Context

The first version targeted one commercial voice platform. Voice agent stacks vary widely:
self-hosted frameworks, custom pipelines, several commercial platforms. An observability
tool tied to one platform's payloads, vocabulary and branding is less useful, and it
risks implying a relationship with that vendor.

## Decision

- Everything after the gateway works only on `NormalizedEvent`. Adapters
  (`BaseVoiceProvider`) do authentication, validation, normalization and personal-data
  stripping at the edge, and are selected by URL (`/webhooks/{provider}`) and
  `ENABLED_PROVIDERS`.
- The primary integration is an open, documented format, `voiceops.event/v1` (the
  generic adapter), which any stack can emit.
- The simulator uses the same format through a `synthetic` adapter that flags data as
  synthetic and alone may carry fault-injection directives.
- Platform-specific adapters (currently Retell AI) are optional, off by default, and
  documented with exactly what was verified.
- End reasons map to a small provider-neutral `end_category`
  (`normal`/`not_connected`/`error`/`unknown`). Each normalized value carries provenance
  (`provider`, `derived`, `estimated`, `synthetic`).

## Consequences

- Adding a platform means one module and its tests. Nothing downstream changes.
- Platform-specific detail that doesn't fit the normalized model (for example, transfer
  attempts) is dropped until the model grows to hold it.
- The generic format is a public contract. Changes must be versioned (`schema`), not
  edited in place.
