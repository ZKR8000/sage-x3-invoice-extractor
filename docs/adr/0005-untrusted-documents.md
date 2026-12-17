# 5. A supplier document is untrusted input

Status: accepted

## Decision

- **Files**: type judged by the content (magic bytes), not the name; size, page and pixel limits; encrypted and corrupted PDFs refused; images opened with a decompression-bomb limit.
- **Prompt injection**: the instructions say the document is data and never instructions; the model reports text addressed to an AI; a pattern check on the text layer catches it even when the model obeys. Either way the document goes to a person. The model's answer can only fill a closed schema, and every value is checked afterwards, so an obeyed instruction cannot send an invoice on its own.
- **Serving files back**: the original is served with `Content-Security-Policy: sandbox`, `no-store` and `nosniff`, so a hostile PDF or image cannot run in the application's origin.
- **Data**: files are named by their SHA-256; logs carry document ids and issue codes, never invoice content; documents and files are deleted after the retention period (90 days by default).
- **Access**: API calls need a Keycloak token with `AP_CLERK` or `ADMIN`; the review pages use their own password and a signed form token. The paid reader cannot run with authentication disabled.

## Consequences

The checks are tested with hostile cases: an executable named `.pdf`, an encrypted PDF, an XXE payload in Factur-X, hidden white text asking the model to approve the invoice.
