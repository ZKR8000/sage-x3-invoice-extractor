# 3. Two models: a cheap reading, a strong one when it matters

Status: accepted

## Decision

- A document with a text layer is read by the cheaper model. If that reading passes every check, it is kept. Otherwise the stronger model reads the document again: a misreading is corrected, a real error of the supplier stays and goes to a person.
- A scan or a photo is always read by both models, and both readings must agree on every field that matters (`READINGS_DISAGREE`), because there is no text layer to check a reading against.
- A document rejected on the first reading (not an invoice, several invoices) is not read again.

The model names and their prices are settings.

## Consequences

Most clean PDFs cost one cheap call. The cost of a document is recorded with each call, and a daily budget stops new readings until the next day (UTC) instead of failing them.
