"""Factur-X / ZUGFeRD: the invoice is already data, in the CII XML embedded in the PDF.

No model is needed: the XML is read as the supplier wrote it. It is parsed with defusedxml, since
it comes from outside.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree.ElementTree import Element  # only the type; parsing uses defusedxml

from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException

from invoice_extractor.domain.model import DocumentKind, ExtractedInvoice, Line, Party, Source
from invoice_extractor.domain.siren import siren_from

_NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
}
_KINDS = {"380": DocumentKind.INVOICE, "381": DocumentKind.CREDIT_NOTE}


class UnreadableFacturXError(ValueError):
    """The embedded XML is not a CII invoice the hub can use."""


def parse(xml: bytes) -> ExtractedInvoice:
    try:
        root = SafeElementTree.fromstring(xml)
    except (SafeElementTree.ParseError, DefusedXmlException) as e:
        raise UnreadableFacturXError("The embedded XML cannot be read") from e
    if root.tag != f"{{{_NS['rsm']}}}CrossIndustryInvoice":
        raise UnreadableFacturXError("The embedded XML is not a CII invoice")

    agreement = _find(root, "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeAgreement")
    settlement = _find(root, "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeSettlement")
    summation = _find(settlement, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    order = _text(agreement, "ram:BuyerOrderReferencedDocument/ram:IssuerAssignedID")
    type_code = _text(root, "rsm:ExchangedDocument/ram:TypeCode") or ""
    if type_code not in _KINDS:
        # 384 (corrected invoice), 389 (self-billing), 751… are real cases the hub does not
        # handle: the document goes to a person rather than being read as a plain invoice.
        raise UnreadableFacturXError(f"Document type code {type_code!r} is not handled")
    return ExtractedInvoice(
        kind=_KINDS[type_code],
        source=Source.FACTURX,
        invoice_number=_text(root, "rsm:ExchangedDocument/ram:ID"),
        issue_date=_date(root, "rsm:ExchangedDocument/ram:IssueDateTime/udt:DateTimeString"),
        due_date=_date(
            settlement, "ram:SpecifiedTradePaymentTerms/ram:DueDateDateTime/udt:DateTimeString"
        ),
        currency=_text(settlement, "ram:InvoiceCurrencyCode"),
        supplier=_party(agreement, "ram:SellerTradeParty"),
        buyer=_party(agreement, "ram:BuyerTradeParty"),
        order_numbers=(order,) if order else (),
        lines=tuple(
            _line(item)
            for item in root.iterfind(
                "rsm:SupplyChainTradeTransaction/ram:IncludedSupplyChainTradeLineItem", _NS
            )
        ),
        total_excl_vat=_amount(summation, "ram:TaxBasisTotalAmount"),
        total_vat=_amount(summation, "ram:TaxTotalAmount"),
        total_incl_vat=_amount(summation, "ram:GrandTotalAmount"),
        document_allowance=_allowances(settlement),
    )


def _party(parent: Element, path: str) -> Party:
    identifier = _text(parent, f"{path}/ram:SpecifiedLegalOrganization/ram:ID")
    return Party(name=_text(parent, f"{path}/ram:Name"), siren=siren_from(identifier or ""))


def _line(item: Element) -> Line:
    price = _amount(
        item, "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:ChargeAmount"
    )
    basis = _amount(
        item, "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:BasisQuantity"
    )
    if price is not None and basis not in (None, Decimal(0), Decimal(1)):
        price = price / basis
    order_line = _text(
        item, "ram:SpecifiedLineTradeAgreement/ram:BuyerOrderReferencedDocument/ram:LineID"
    )
    return Line(
        line_number=int(_text(item, "ram:AssociatedDocumentLineDocument/ram:LineID") or 0),
        item_code=_text(item, "ram:SpecifiedTradeProduct/ram:SellerAssignedID"),
        description=_text(item, "ram:SpecifiedTradeProduct/ram:Name"),
        quantity=_amount(item, "ram:SpecifiedLineTradeDelivery/ram:BilledQuantity"),
        unit_price=price,
        net_amount=_amount(
            item,
            "ram:SpecifiedLineTradeSettlement/ram:SpecifiedTradeSettlementLineMonetarySummation/"
            "ram:LineTotalAmount",
        ),
        vat_rate=_amount(
            item,
            "ram:SpecifiedLineTradeSettlement/ram:ApplicableTradeTax/ram:RateApplicablePercent",
        ),
        order_line=int(order_line) if order_line and order_line.isdigit() else None,
    )


def _allowances(settlement: Element) -> Decimal | None:
    total = Decimal(0)
    for charge in settlement.iterfind("ram:SpecifiedTradeAllowanceCharge", _NS):
        amount = _amount(charge, "ram:ActualAmount") or Decimal(0)
        is_charge = _text(charge, "ram:ChargeIndicator/udt:Indicator") == "true"
        total += amount if is_charge else -amount
    return total or None


def _find(parent: Element, path: str) -> Element:
    found = parent.find(path, _NS)
    if found is None:
        raise UnreadableFacturXError(f"The embedded XML has no {path.rsplit('/', 1)[-1]}")
    return found


def _text(parent: Element, path: str) -> str | None:
    found = parent.find(path, _NS)
    if found is None or found.text is None or not found.text.strip():
        return None
    return found.text.strip()


def _amount(parent: Element, path: str) -> Decimal | None:
    text = _text(parent, path)
    if text is None:
        return None
    try:
        return Decimal(text)
    except InvalidOperation as e:
        raise UnreadableFacturXError(f"{path} is not a number: {text!r}") from e


def _date(parent: Element, path: str) -> date | None:
    text = _text(parent, path)
    if text is None:
        return None
    if len(text) != 8 or not text.isdigit():
        raise UnreadableFacturXError(f"{path} is not a date (format 102): {text!r}")
    return date(int(text[:4]), int(text[4:6]), int(text[6:]))
