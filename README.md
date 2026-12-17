# Sage X3 Invoice Extractor

[![CI](https://github.com/ZKR8000/sage-x3-invoice-extractor/actions/workflows/ci.yml/badge.svg)](https://github.com/ZKR8000/sage-x3-invoice-extractor/actions/workflows/ci.yml)

Supplier invoices as PDF, scans or photos in, checked UBL invoices out. The extractor reads each document with Claude, checks what it read against the document and against accounting rules, and hands the invoice to the [Sage X3 Invoice Hub](https://github.com/ZKR8000/sage-x3-invoice-hub), which matches it with the purchase order and posts it into Sage X3. Anything doubtful goes to a person first.

Python 3.13 · FastAPI · Claude API (structured outputs) · SQLAlchemy · PostgreSQL · Keycloak · Docker · GitHub Actions

All data is fictitious.

> **En bref.** Lecture automatique des factures fournisseurs (PDF, scans, photos, Factur-X) avec Claude, contrôles comptables au centime, file de revue pour un humain, puis envoi au hub Sage X3 au format UBL. Rien n'est envoyé seul en cas de doute.

## Why

Since the French e-invoicing reform, more and more invoices arrive as structured data (Factur-X). Many still arrive as PDFs, scans or phone photos, and someone types them into the ERP. A language model can read them, but a model that reads "234,00 €" as 284 and sounds sure of it is worse than no model. This project is about reading invoices with a model **without trusting the model**.

## How it works

```mermaid
flowchart LR
    U[Upload<br>PDF · scan · photo] --> F{Factur-X<br>inside?}
    F -- yes --> X[Read the XML<br>no model]
    F -- no --> P[Cheap model<br>transcribes]
    P -- scan --> S[Strong model<br>reads again]
    S --> A{Both readings<br>agree?}
    P -- text PDF --> E{Every value<br>found and checked?}
    E -- no --> S2[Strong model<br>reads again]
    X & A & E & S2 --> C[Business checks<br>to the cent]
    C -- no issue --> H[UBL to the hub]
    C -- issue --> R[Review page]
    C -- not one invoice --> J[Rejected]
    R -- approved --> H
```

1. **Factur-X first.** The supplier's own XML is the truth; no model is called ([ADR 1](docs/adr/0001-factur-x-first.md)).
2. **The model transcribes, the code computes.** The model returns each value as printed with the words it read it from. The code parses numbers and dates, refuses ambiguous ones, and checks that every value is printed in the document ([ADR 2](docs/adr/0002-transcribe-do-not-compute.md)).
3. **Two models.** A clean reading by the cheap model is kept; a reading with a problem is redone by the strong model; a scan is read by both and they must agree ([ADR 3](docs/adr/0003-two-models.md)).
4. **Business checks.** Line amounts, VAT by rate, totals to the cent, SIREN check digit, issue and due dates, one purchase order and its line numbers.
5. **Nothing goes alone on doubt.** Any issue sends the invoice to a person; there is no confidence score to tune ([ADR 4](docs/adr/0004-nothing-goes-alone-on-doubt.md)).

## Problems it handles

| Problem | What happens |
|---|---|
| PDF with text, scan, phone photo | Text PDFs are checked against their text layer; scans and photos are read twice and compared |
| Factur-X, broken Factur-X | Read without a model; a broken or unsupported one is read by the model and reviewed |
| Quote, delivery note, two invoices in one file | Rejected with the reason |
| Credit note | Sent to a person (the hub takes invoices only) |
| `1.234,56` vs `1,234.56`, `03/04/2026` | Read with the document's convention; refused when ambiguous, never guessed |
| A value the model invented | `NOT_FOUND_IN_DOCUMENT` when the document has a text layer |
| Supplier's arithmetic error | Caught by the totals check, kept for a person even after a second reading |
| Hidden text telling the AI to approve the invoice | Caught by the model and by a pattern check; reviewed ([ADR 5](docs/adr/0005-untrusted-documents.md)) |
| No purchase order, several orders, global discount | Reviewed with the reason |
| Same file uploaded twice | Same document (SHA-256) |
| Encrypted, corrupted, oversized file, `.exe` renamed `.pdf` | Refused at upload with a code |
| API down or overloaded, hub down | Retried with a growing delay, then failed and retryable by hand ([ADR 6](docs/adr/0006-queue-in-the-database.md)) |
| Hub refuses the invoice (unknown order…) | Back to a person with the hub's reasons |
| Cost | Recorded per call; a daily budget makes documents wait for the next day |
| Personal data | Files named by hash, no invoice content in logs, deletion after 90 days |

## Evaluation

24 generated documents cover the cases above ([evaluation/cases.py](evaluation/cases.py)): French and English layouts, two VAT rates, a two-page invoice, scans with noise and rotation, a JPEG photo, Factur-X, injections, errors of the supplier and of the model.

```bash
uv run python -m evaluation.evaluate                      # recorded readings, no key
EXTRACTOR_ANTHROPIC_API_KEY=... uv run python -m evaluation.evaluate --reader claude
```

With the recorded readings: **24/24 right decisions, 0 unsafe sends** ([report](evaluation/report-replay.md)). Those recordings are written from the ground truth, so this run checks the decision logic, not Claude ([ADR 7](docs/adr/0007-offline-by-default.md)). The run with `--reader claude` measures the model on the same documents (field accuracy, decisions, cost, time); its figures are not published here yet.

## Review pages

![Review page: the document next to the editable reading, with the issue found](docs/images/review-detail.png)

A person sees the document next to the reading, with each issue and the field it concerns, corrects what is wrong, and approves or rejects. The checks run again on the correction.

## Run it

Requirements: Docker. Port 8090 must be free.

```bash
docker compose up --build --wait
python3 demo/smoke.py                 # uploads the 24 documents and checks each decision
```

Then open http://localhost:8090/review (user `reviewer`, password `demo`) and http://localhost:8090/docs for the API. This demo answers from the recordings, needs no key and has no sign-in on the API.

### With Claude and the hub

Set, in `.env` or the environment:

```bash
EXTRACTOR_READER=claude
EXTRACTOR_ANTHROPIC_API_KEY=...
EXTRACTOR_AUTH=oidc                                   # Keycloak of the hub, realm invoice-hub
EXTRACTOR_HUB_INVOICES_URL=http://localhost:8080/api/v1/invoices
EXTRACTOR_HUB_TOKEN_URL=http://localhost:8180/realms/invoice-hub/protocol/openid-connect/token
EXTRACTOR_HUB_CLIENT_SECRET=invoice-extractor-secret  # demo secret of the hub's realm
EXTRACTOR_REVIEW_PASSWORD=...
EXTRACTOR_SECRET_KEY=...
```

Model names, prices per million tokens and the daily budget are settings too ([config.py](src/invoice_extractor/config.py)); check them against your own price list.

## Develop

```bash
uv sync
uv run pytest                 # 253 tests, coverage gate 90 %
uv run ruff check && uv run ruff format --check && uv run mypy
uv run python -m evaluation.generate     # rebuild the documents and recordings
```

`EXTRACTOR_TEST_POSTGRES_URL` runs the queue tests on a throwaway PostgreSQL database, as the CI does.

## Engineering choices

- **Structured outputs** with a closed JSON schema; refusals, truncated answers and off-schema answers become a reviewed failure, not a crash.
- **Error handling by kind**: an outage is retried, a refusal is shown to a person, a bug is logged; the worker never stops.
- **Queue in the database** with conditional updates; crash-safe claims; tested with concurrent workers on PostgreSQL.
- **Security**: Keycloak JWT (RS256/ES256, issuer and expiry checked), roles, signed review forms, sandboxed file serving, security headers, XXE-safe XML.
- **Observability**: JSON logs, Prometheus metrics (documents by outcome, cost and tokens by model, exports, retries, reading time), health check.
- **Quality gates**: ruff, mypy strict on code and tests, 90 % coverage, warnings as errors, CodeQL, Dependabot, Docker Compose end-to-end test in CI.

## Status

- The model's accuracy on these documents has not been measured yet (it needs an API key); the decision logic has.
- Handwritten invoices are out of scope, and credit notes are left to a person until the hub takes them.
- The hub side (service account `invoice-extractor` with the `AP_CLERK` role) is in the hub's Keycloak realm.

## Docs

- [docs/adr](docs/adr): seven decisions, from "Factur-X first" to "offline by default, honest about it".
- [evaluation](evaluation): the cases, the generator and the evaluation.
