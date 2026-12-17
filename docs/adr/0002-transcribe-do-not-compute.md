# 2. The model transcribes, the code computes

Status: accepted

## Context

A language model asked for "the total as a number" may round, convert a separator, complete a missing value or compute what it expects to see. Such an answer looks right and cannot be checked.

## Decision

The model returns each value exactly as printed (`"1 234,56 €"`), with the words it read it from, and an empty string when the value is not printed. It never computes. The code then:

- parses numbers and dates with the document's convention (French or English), and refuses an ambiguous value instead of guessing (`1,234` without a convention, `03/04/2026`);
- checks that each value is inside its quote and each quote inside the PDF's text layer (`NOT_FOUND_IN_DOCUMENT`);
- runs the business checks (line amounts, VAT by rate rounded half up then added, totals to the cent, SIREN check digit, order reference).

The answer format is a JSON schema enforced by the API (structured outputs), every object closed.

## Consequences

An invented or misread value is caught when the PDF has a text layer. Line values are checked against the whole text, not against their position on the line, so a misread quantity that happens to appear elsewhere on the page passes this check; the line and total checks then usually catch it. Scans have no text layer: see [ADR 3](0003-two-models.md).
