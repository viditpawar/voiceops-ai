# 0001. ElasticMQ (JVM build, persistent) as the local SQS

**Status:** Accepted. Amended in December 2026 after a data-loss incident during load
testing.

## Context

Production uses Amazon SQS standard queues with a redrive policy. Local development and
CI need something with the same API and semantics (visibility timeout,
`ChangeMessageVisibility`, `ApproximateReceiveCount`, redrive to a DLQ). It must not need
an AWS account. The options were LocalStack, ElasticMQ, or an abstraction with an
in-process fake.

## Decision

Use ElasticMQ behind the same `boto3` client code that production uses; only the
endpoint URL differs. Queues and the redrive policy are declared in
`infra/local/elasticmq.conf`.

**Amendment.** Use the **JVM** image (`softwaremill/elasticmq`) with `messages-storage`
enabled (H2 on a named volume), not the native image. The native image keeps messages only
in memory. When Docker Compose recreated the container (a configuration hash changed
because the drive letter in a bind-mount path changed case on Windows), about 28,000
acknowledged messages were lost. With persistence, a forced recreation holding 4,000
messages lost none. CI still uses the native image because each job's queue is throwaway.

## Consequences

- No AWS credentials are needed to develop or test. The same code paths, retry logic and
  DLQ handling run locally.
- ElasticMQ is not SQS. Exact `ApproximateNumberOf*` timing, IAM and KMS are not
  emulated, and Terraform's queue policies are not exercised locally.
- The JVM image starts more slowly (a few seconds) and uses more memory than the native
  build.
