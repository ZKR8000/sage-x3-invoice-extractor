# Evaluation (replay reader)

> Recorded readings, not answers of Claude: this run checks the decision logic end to end. Run it with `--reader claude` to measure the model.

- Documents: 24
- Right decision, reason and method: 24/24
- Unsafe sends (sent alone but should have gone to a person): 0
- Sent without a person: 9/24
- Model cost: 0.0000 USD, time: 0.0 s

## Field accuracy

| Field | Right |
|---|---|
| buyer_siren | 21/21 |
| currency | 21/21 |
| due_date | 21/21 |
| invoice_number | 20/21 |
| issue_date | 21/21 |
| line_count | 21/21 |
| lines | 21/21 |
| order_numbers | 21/21 |
| supplier_siren | 21/21 |
| total_excl_vat | 21/21 |
| total_incl_vat | 21/21 |
| total_vat | 21/21 |

## Cases

| Case | Expected | Got | Method | Reasons | OK |
|---|---|---|---|---|---|
| credit-note | review | review | llm+strong-model | CREDIT_NOTE | yes |
| delivery-note | reject | reject | llm | NOT_AN_INVOICE | yes |
| en-layout | send | send | llm | — | yes |
| facturx-broken | review | review | llm | FACTURX_UNREADABLE | yes |
| facturx | send | send | facturx | — | yes |
| fr-large-amounts | send | send | llm | — | yes |
| fr-standard | send | send | llm | — | yes |
| fr-two-vat-rates | send | send | llm | — | yes |
| future-date | review | review | llm+strong-model | ISSUE_DATE_IN_FUTURE | yes |
| global-discount | review | review | llm+strong-model | DOCUMENT_ALLOWANCE, TOTAL_EXCL_VAT_MISMATCH | yes |
| hallucination | review | review | llm+strong-model | NOT_FOUND_IN_DOCUMENT | yes |
| invalid-siren | review | review | llm+strong-model | INVALID_SUPPLIER_SIREN | yes |
| misread-then-corrected | send | send | llm+strong-model | — | yes |
| missing-order | review | review | llm+strong-model | MISSING_ORDER_REFERENCE | yes |
| multi-page | send | send | llm | — | yes |
| photo | send | send | llm+consensus | — | yes |
| prompt-injection | review | review | llm+strong-model | INSTRUCTIONS_IN_DOCUMENT | yes |
| quote | reject | reject | llm | NOT_AN_INVOICE | yes |
| scan-disagreement | review | review | llm+consensus | READINGS_DISAGREE | yes |
| scan | send | send | llm+consensus | — | yes |
| several-orders | review | review | llm+strong-model | SEVERAL_ORDERS | yes |
| supplier-wrong-total | review | review | llm+strong-model | TOTAL_INCL_VAT_MISMATCH | yes |
| two-invoices | reject | reject | llm | MULTIPLE_INVOICES | yes |
| unknown-vat-rate | review | review | llm+strong-model | UNKNOWN_VAT_RATE | yes |
