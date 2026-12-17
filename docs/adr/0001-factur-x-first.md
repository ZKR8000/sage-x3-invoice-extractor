# 1. Factur-X first, a model only when there is no structured data

Status: accepted

## Context

A Factur-X PDF carries the supplier's own invoice as CII XML. Reading the picture of a document that also holds its data would add cost and a chance of error for nothing.

## Decision

The embedded XML is read first. When it is there and readable, no model is called. A Factur-X that cannot be read (broken XML, a date not in format 102, a document type the hub does not handle such as 384 or 389) is not trusted: the issue `FACTURX_UNREADABLE` is recorded, the model reads the PDF, and the document goes to a person.

## Consequences

Structured invoices cost nothing and are exact. As the share of Factur-X grows with the French e-invoicing reform, the model is called less. The XML is parsed with defusedxml (no entities, no external references).
