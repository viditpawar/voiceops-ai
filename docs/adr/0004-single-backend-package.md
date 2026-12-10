# 0004. One backend package, several entrypoints

**Status:** Accepted

## Context

The gateway/API, worker and simulator share the normalized event model, ORM models,
settings and provider adapters. The original brief proposed separate services plus a
`packages/shared` library.

## Decision

One Python package (`apps/backend/voiceops`) built into **one image** with three
entrypoints: `voiceops-api`, `voiceops-worker` and `voiceops-sim`. Each runs as its own
container or ECS service, with its own scaling and its own IAM role. `packages/shared`
was not created: there is no code shared between TypeScript and Python. The contract
between them is the OpenAPI document and `apps/web/src/lib/types.ts`.

## Consequences

- A schema or model change ships atomically across the processes that use it, with no
  version-skew matrix to manage.
- The runtime isolation boundary (process, container, task role) is the same as with
  separate repositories.
- The image includes code some entrypoints never run, a few MB in total. The worker could
  in principle import API code; code review and the module layout keep the dependency
  direction clean.
