# 6. The work queue is the document table

Status: accepted

## Context

Readings take seconds and the API can be down for minutes. A message broker would add a moving part for a few documents per minute.

## Decision

The document table is the queue. A worker claims a document by moving it from one status to the next in a conditional `UPDATE`, so two workers never take the same document, on SQLite as on PostgreSQL (tested with four threads on PostgreSQL in CI). A document left in a working status for ten minutes after a crash is taken again.

An unavailable API or hub is retried with a growing delay (30 s, 1 min, 2 min, up to 30 min), then the document fails after five attempts and can be retried by hand. A refusal by the hub is not retried: the invoice goes back to a person with the hub's reasons.

## Consequences

One database, no broker. The hub keeps Kafka for its own events; the extractor only calls its public API with a client-credentials token, as any client would.
