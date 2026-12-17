"""The invoice as a UBL 2.1 document, in the shape the hub's invoice-intake reads."""

from __future__ import annotations

from decimal import Decimal
from xml.etree.ElementTree import Element, SubElement, register_namespace, tostring

from invoice_extractor.domain.model import ExtractedInvoice

_INV = "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
_CAC = "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
_CBC = "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
_SIREN_SCHEME = "0002"
register_namespace("", _INV)
register_namespace("cac", _CAC)
register_namespace("cbc", _CBC)


class IncompleteInvoiceError(ValueError):
    """The invoice lacks something UBL requires; it must not be sent."""


def to_ubl(invoice: ExtractedInvoice) -> bytes:
    _require_complete(invoice)
    root = Element(f"{{{_INV}}}Invoice")
    _cbc(root, "CustomizationID", "urn:cen.eu:en16931:2017")
    _cbc(root, "ID", invoice.invoice_number)
    _cbc(root, "IssueDate", invoice.issue_date.isoformat() if invoice.issue_date else None)
    if invoice.due_date:
        _cbc(root, "DueDate", invoice.due_date.isoformat())
    _cbc(root, "InvoiceTypeCode", "380")
    _cbc(root, "DocumentCurrencyCode", invoice.currency)
    _cbc(_cac(root, "OrderReference"), "ID", invoice.order_number)
    _party(root, "AccountingSupplierParty", invoice.supplier.name, invoice.supplier.siren)
    _party(root, "AccountingCustomerParty", invoice.buyer.name, invoice.buyer.siren)
    currency = invoice.currency or ""
    _amount(_cac(root, "TaxTotal"), "TaxAmount", invoice.total_vat, currency)
    totals = _cac(root, "LegalMonetaryTotal")
    _amount(totals, "LineExtensionAmount", invoice.total_excl_vat, currency)
    _amount(totals, "TaxExclusiveAmount", invoice.total_excl_vat, currency)
    _amount(totals, "TaxInclusiveAmount", invoice.total_incl_vat, currency)
    _amount(totals, "PayableAmount", invoice.total_incl_vat, currency)
    for line in invoice.lines:
        element = _cac(root, "InvoiceLine")
        _cbc(element, "ID", str(line.line_number))
        quantity = _cbc(element, "InvoicedQuantity", _plain(line.quantity))
        quantity.set("unitCode", "C62")
        _amount(element, "LineExtensionAmount", line.net_amount, currency)
        _cbc(_cac(element, "OrderLineReference"), "LineID", str(line.order_line))
        item = _cac(element, "Item")
        _cbc(item, "Name", line.description or line.item_code or "")
        if line.item_code:
            _cbc(_cac(item, "SellersItemIdentification"), "ID", line.item_code)
        tax = _cac(item, "ClassifiedTaxCategory")
        _cbc(tax, "ID", "S" if line.vat_rate else "Z")
        _cbc(tax, "Percent", _plain(line.vat_rate))
        _amount(_cac(element, "Price"), "PriceAmount", line.unit_price, currency)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(root, encoding="unicode").encode()


def _require_complete(invoice: ExtractedInvoice) -> None:
    missing = [
        name
        for name, value in (
            ("invoice_number", invoice.invoice_number),
            ("issue_date", invoice.issue_date),
            ("currency", invoice.currency),
            ("order_number", invoice.order_number),
            ("supplier.siren", invoice.supplier.siren),
            ("buyer.siren", invoice.buyer.siren),
            ("total_excl_vat", invoice.total_excl_vat),
            ("total_vat", invoice.total_vat),
            ("total_incl_vat", invoice.total_incl_vat),
        )
        if value is None
    ]
    if not invoice.lines:
        missing.append("lines")
    for line in invoice.lines:
        if None in (
            line.quantity,
            line.unit_price,
            line.net_amount,
            line.vat_rate,
            line.order_line,
        ):
            missing.append(f"lines[{line.line_number}]")
    if missing:
        raise IncompleteInvoiceError("Cannot build UBL, missing: " + ", ".join(missing))


def _party(root: Element, role: str, name: str | None, siren: str | None) -> None:
    entity = _cac(_cac(_cac(root, role), "Party"), "PartyLegalEntity")
    _cbc(entity, "RegistrationName", name or "")
    _cbc(entity, "CompanyID", siren).set("schemeID", _SIREN_SCHEME)


def _cac(parent: Element, name: str) -> Element:
    return SubElement(parent, f"{{{_CAC}}}{name}")


def _cbc(parent: Element, name: str, text: str | None) -> Element:
    element = SubElement(parent, f"{{{_CBC}}}{name}")
    element.text = text or ""
    return element


def _amount(parent: Element, name: str, value: Decimal | None, currency: str) -> None:
    _cbc(parent, name, _plain(value)).set("currencyID", currency)


def _plain(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")
