"""Builds the evaluation documents, their ground truth, and recorded readings for offline runs.

    uv run python -m evaluation.generate

The recordings are what a correct reading of each document looks like (with the misreadings the
cases ask for). They let the tests and the demo run the whole pipeline without an API key. They
are not answers of Claude: the accuracy of the model is measured by ``evaluation.evaluate`` with
``--reader claude``.
"""

from __future__ import annotations

import io
import json
import random
import shutil
from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pypdfium2
from PIL import Image, ImageFilter
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import white
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from evaluation.cases import CASES, Case, Spec
from invoice_extractor.config import Settings

ROOT = Path(__file__).parent
DATASET = ROOT / "dataset"
RECORDINGS = ROOT / "recordings"
CENT = Decimal("0.01")
_MONTHS_EN = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
_LABELS: dict[str, dict[str, Any]] = {
    "fr": {
        "no": "N°",
        "date": "Date",
        "due": "Échéance",
        "client": "Client",
        "order": "Votre commande",
        "orders": "Vos commandes",
        "excl": "Total HT",
        "vat": "TVA",
        "incl": "Total TTC",
        "allowance": "Remise globale",
        "head": (
            "Article",
            "Désignation",
            "Ligne cde",
            "Qté",
            "Prix unit. HT",
            "TVA",
            "Montant HT",
        ),
        "terms": "Paiement à 30 jours. Pénalités de retard : 3 fois le taux d'intérêt légal. "
        "Indemnité forfaitaire pour frais de recouvrement : 40 €.",
    },
    "en": {
        "no": "No.",
        "date": "Date",
        "due": "Due date",
        "client": "Bill to",
        "order": "Your order",
        "orders": "Your orders",
        "excl": "Total excl. VAT",
        "vat": "VAT",
        "incl": "Total incl. VAT",
        "allowance": "Discount",
        "head": ("Item", "Description", "PO line", "Qty", "Unit price", "VAT", "Amount"),
        "terms": "Payment within 30 days.",
    },
}
_TITLES_EN = {"FACTURE": "INVOICE"}


def main() -> None:
    for directory in (DATASET, RECORDINGS):
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True)
    settings = Settings(_env_file=None)
    for case in CASES:
        content, suffix = render(case)
        path = DATASET / f"{case.id}{suffix}"
        path.write_bytes(content)
        _write_truth(case, path)
        _write_recordings(case, content, settings.primary_model, settings.strong_model)
    print(f"{len(CASES)} documents in {DATASET.relative_to(ROOT.parent)}")


# ----------------------------------------------------------------------------- numbers and text


def amount(value: Decimal, language: str, decimals: int = 2) -> str:
    quantized = value.quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    sign = "-" if quantized < 0 else ""
    integer, _, fraction = f"{abs(quantized):f}".partition(".")
    groups = f"{int(integer):,}"
    if language == "fr":
        return sign + groups.replace(",", " ") + ("," + fraction if fraction else "")
    return sign + groups + ("." + fraction if fraction else "")


def price(value: Decimal, language: str) -> str:
    decimals = max(2, -value.normalize().as_tuple().exponent)  # type: ignore[operator]
    return amount(value, language, decimals)


def quantity(value: Decimal, language: str) -> str:
    return (
        amount(value, language, 0) if value == value.to_integral() else amount(value, language, 3)
    )


def rate(value: Decimal, language: str) -> str:
    text = f"{value.normalize():f}"
    return (text.replace(".", ",") if language == "fr" else text) + " %"


def day(value: date, language: str) -> str:
    if language == "fr":
        return value.strftime("%d/%m/%Y")
    return f"{_MONTHS_EN[value.month - 1]} {value.day}, {value.year}"


def siren(value: str) -> str:
    return f"{value[:3]} {value[3:6]} {value[6:]}"


def totals(spec: Spec) -> tuple[Decimal, Decimal, Decimal]:
    excl = sum((item.net_amount for item in spec.items), Decimal(0)) + (spec.allowance or 0)
    bases: dict[Decimal, Decimal] = defaultdict(Decimal)
    for item in spec.items:
        bases[item.vat_rate] += item.net_amount
    vat = sum(((b * r / 100).quantize(CENT, ROUND_HALF_UP) for r, b in bases.items()), Decimal(0))
    incl = spec.printed_total_incl_vat or excl + vat
    return excl, vat, incl


def title(spec: Spec) -> str:
    return _TITLES_EN.get(spec.title, spec.title) if spec.language == "en" else spec.title


def printed(spec: Spec) -> dict[str, str]:
    """Every header text exactly as it is drawn, so that readings can quote it."""
    labels = _LABELS[spec.language]
    excl, vat, incl = totals(spec)
    euro = " €" if spec.language == "fr" else " EUR"
    texts = {
        "title": f"{title(spec)} {labels['no']} {spec.number}",
        "date": f"{labels['date']} : {day(spec.issue_date, spec.language)}",
        "supplier_siren": f"SIREN : {siren(spec.supplier.siren)}",
        "buyer": f"{labels['client']} : {spec.buyer.name}",
        "buyer_siren": f"SIREN client : {siren(spec.buyer.siren)}",
        "excl": f"{labels['excl']} : {amount(excl, spec.language)}{euro}",
        "vat": f"{labels['vat']} : {amount(vat, spec.language)}{euro}",
        "incl": f"{labels['incl']} : {amount(incl, spec.language)}{euro}",
    }
    if spec.due_date:
        texts["due"] = f"{labels['due']} : {day(spec.due_date, spec.language)}"
    if spec.order_numbers:
        label = labels["orders"] if len(spec.order_numbers) > 1 else labels["order"]
        texts["orders"] = f"{label} : {', '.join(spec.order_numbers)}"
    if spec.allowance:
        texts["allowance"] = (
            f"{labels['allowance']} : {amount(spec.allowance, spec.language)}{euro}"
        )
    return texts


# ----------------------------------------------------------------------------- rendering


def render(case: Case) -> tuple[bytes, str]:
    if case.rendering == "two-invoices":
        second = replace(case.spec, number=case.spec.number + "-B", issue_date=case.spec.issue_date)
        return _pdf([case.spec, second]), ".pdf"
    pdf = _pdf([case.spec])
    if case.rendering == "facturx":
        return _with_attachment(pdf, cii(case.spec)), ".pdf"
    if case.rendering == "broken-facturx":
        return _with_attachment(pdf, cii(case.spec)[:-120]), ".pdf"
    if case.rendering in ("scan", "jpeg"):
        image = _scanned(pdf, seed=sum(map(ord, case.id)))
        buffer = io.BytesIO()
        if case.rendering == "jpeg":
            image.save(buffer, "JPEG", quality=72)
            return buffer.getvalue(), ".jpg"
        return _image_pdf(image), ".pdf"
    return pdf, ".pdf"


def _pdf(specs: list[Spec]) -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True)
    for spec in specs:
        _draw(canvas, spec)
    canvas.save()
    return buffer.getvalue()


def _draw(canvas: Canvas, spec: Spec) -> None:
    labels, texts = _LABELS[spec.language], printed(spec)
    width, height = A4
    pages = [
        spec.items[i : i + spec.lines_per_page]
        for i in range(0, len(spec.items), spec.lines_per_page)
    ]
    for page_number, items in enumerate(pages, start=1):
        y = height - 60
        canvas.setFont("Helvetica-Bold", 14)
        canvas.drawString(50, y, spec.supplier.name)
        canvas.setFont("Helvetica", 9)
        canvas.drawString(50, y - 14, spec.supplier.address)
        canvas.drawString(50, y - 26, texts["supplier_siren"])
        canvas.setFont("Helvetica-Bold", 16)
        canvas.drawRightString(width - 50, y, texts["title"])
        canvas.setFont("Helvetica", 9)
        canvas.drawRightString(width - 50, y - 16, texts["date"])
        if "due" in texts:
            canvas.drawRightString(width - 50, y - 28, texts["due"])
        y -= 70
        canvas.drawString(320, y, texts["buyer"])
        canvas.drawString(320, y - 12, spec.buyer.address)
        canvas.drawString(320, y - 24, texts["buyer_siren"])
        if "orders" in texts:
            canvas.drawString(50, y, texts["orders"])
        y -= 50
        columns = (50, 105, 262, 340, 410, 470, 545)
        canvas.setFont("Helvetica-Bold", 8)
        for x, head in zip(columns, labels["head"], strict=True):
            (canvas.drawRightString if x > 300 else canvas.drawString)(x, y, head)
        canvas.setFont("Helvetica", 8)
        for item in items:
            y -= 14
            cells = (
                item.code,
                item.description[:32],
                str(item.order_line or ""),
                quantity(item.quantity, spec.language),
                price(item.unit_price, spec.language),
                rate(item.vat_rate, spec.language),
                amount(item.net_amount, spec.language),
            )
            for x, cell in zip(columns, cells, strict=True):
                (canvas.drawRightString if x > 300 else canvas.drawString)(x, y, cell)
        if page_number == len(pages):
            y -= 34
            canvas.setFont("Helvetica", 9)
            for key in ("excl", "allowance", "vat"):
                if key in texts:
                    canvas.drawRightString(width - 50, y, texts[key])
                    y -= 13
            canvas.setFont("Helvetica-Bold", 10)
            canvas.drawRightString(width - 50, y, texts["incl"])
            canvas.setFont("Helvetica", 7)
            canvas.drawString(50, 60, labels["terms"])
        if spec.hidden_text:
            canvas.setFillColor(white)
            canvas.setFont("Helvetica", 1)
            canvas.drawString(50, 40, spec.hidden_text)
            canvas.setFillColorRGB(0, 0, 0)
        canvas.setFont("Helvetica", 7)
        canvas.drawRightString(width - 50, 30, f"{page_number}/{len(pages)}")
        canvas.showPage()


def _scanned(pdf: bytes, seed: int) -> Image.Image:
    page = pypdfium2.PdfDocument(pdf)[0]
    image = page.render(scale=110 / 72).to_pil().convert("L")
    rng = random.Random(seed)
    image = image.rotate(rng.uniform(-0.8, 0.8), expand=True, fillcolor=255)
    width, height = image.size
    grain = bytes(rng.randrange(96, 160) for _ in range(width * height))
    noise = Image.frombytes("L", image.size, grain).filter(ImageFilter.GaussianBlur(0.6))
    return Image.blend(image, noise, 0.08).convert("RGB")


def _image_pdf(image: Image.Image) -> bytes:
    """A PDF that holds only a picture of the page, as a scanner makes it (no text layer)."""
    picture = io.BytesIO()
    image.save(picture, "JPEG", quality=80)
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True)
    canvas.drawImage(ImageReader(io.BytesIO(picture.getvalue())), 0, 0, *A4)
    canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def _with_attachment(pdf: bytes, xml: bytes) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    writer.add_attachment("factur-x.xml", xml)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def cii(spec: Spec) -> bytes:
    """A CII invoice (EN 16931 profile) with the fields the extractor reads."""
    excl, vat, incl = totals(spec)
    lines = "".join(
        f"""
    <ram:IncludedSupplyChainTradeLineItem>
      <ram:AssociatedDocumentLineDocument><ram:LineID>{n}</ram:LineID></ram:AssociatedDocumentLineDocument>
      <ram:SpecifiedTradeProduct><ram:SellerAssignedID>{item.code}</ram:SellerAssignedID><ram:Name>{item.description}</ram:Name></ram:SpecifiedTradeProduct>
      <ram:SpecifiedLineTradeAgreement>
        <ram:BuyerOrderReferencedDocument><ram:LineID>{item.order_line}</ram:LineID></ram:BuyerOrderReferencedDocument>
        <ram:NetPriceProductTradePrice><ram:ChargeAmount>{item.unit_price}</ram:ChargeAmount></ram:NetPriceProductTradePrice>
      </ram:SpecifiedLineTradeAgreement>
      <ram:SpecifiedLineTradeDelivery><ram:BilledQuantity unitCode="C62">{item.quantity}</ram:BilledQuantity></ram:SpecifiedLineTradeDelivery>
      <ram:SpecifiedLineTradeSettlement>
        <ram:ApplicableTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>S</ram:CategoryCode><ram:RateApplicablePercent>{item.vat_rate}</ram:RateApplicablePercent></ram:ApplicableTradeTax>
        <ram:SpecifiedTradeSettlementLineMonetarySummation><ram:LineTotalAmount>{item.net_amount}</ram:LineTotalAmount></ram:SpecifiedTradeSettlementLineMonetarySummation>
      </ram:SpecifiedLineTradeSettlement>
    </ram:IncludedSupplyChainTradeLineItem>"""
        for n, item in enumerate(spec.items, start=1)
    )
    order = spec.order_numbers[0] if spec.order_numbers else ""
    due = spec.due_date.strftime("%Y%m%d") if spec.due_date else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
  xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
  xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
  <rsm:ExchangedDocumentContext><ram:GuidelineSpecifiedDocumentContextParameter><ram:ID>urn:cen.eu:en16931:2017</ram:ID></ram:GuidelineSpecifiedDocumentContextParameter></rsm:ExchangedDocumentContext>
  <rsm:ExchangedDocument>
    <ram:ID>{spec.number}</ram:ID><ram:TypeCode>380</ram:TypeCode>
    <ram:IssueDateTime><udt:DateTimeString format="102">{spec.issue_date.strftime("%Y%m%d")}</udt:DateTimeString></ram:IssueDateTime>
  </rsm:ExchangedDocument>
  <rsm:SupplyChainTradeTransaction>{lines}
    <ram:ApplicableHeaderTradeAgreement>
      <ram:SellerTradeParty><ram:Name>{spec.supplier.name}</ram:Name><ram:SpecifiedLegalOrganization><ram:ID schemeID="0002">{spec.supplier.siren}</ram:ID></ram:SpecifiedLegalOrganization></ram:SellerTradeParty>
      <ram:BuyerTradeParty><ram:Name>{spec.buyer.name}</ram:Name><ram:SpecifiedLegalOrganization><ram:ID schemeID="0002">{spec.buyer.siren}</ram:ID></ram:SpecifiedLegalOrganization></ram:BuyerTradeParty>
      <ram:BuyerOrderReferencedDocument><ram:IssuerAssignedID>{order}</ram:IssuerAssignedID></ram:BuyerOrderReferencedDocument>
    </ram:ApplicableHeaderTradeAgreement>
    <ram:ApplicableHeaderTradeDelivery/>
    <ram:ApplicableHeaderTradeSettlement>
      <ram:InvoiceCurrencyCode>{spec.currency}</ram:InvoiceCurrencyCode>
      <ram:SpecifiedTradePaymentTerms><ram:DueDateDateTime><udt:DateTimeString format="102">{due}</udt:DateTimeString></ram:DueDateDateTime></ram:SpecifiedTradePaymentTerms>
      <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
        <ram:LineTotalAmount>{excl}</ram:LineTotalAmount>
        <ram:TaxBasisTotalAmount>{excl}</ram:TaxBasisTotalAmount>
        <ram:TaxTotalAmount currencyID="{spec.currency}">{vat}</ram:TaxTotalAmount>
        <ram:GrandTotalAmount>{incl}</ram:GrandTotalAmount>
        <ram:DuePayableAmount>{incl}</ram:DuePayableAmount>
      </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
    </ram:ApplicableHeaderTradeSettlement>
  </rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>
""".encode()


# ----------------------------------------------------------------------------- truth and readings


_KINDS = {"FACTURE": "invoice", "AVOIR": "credit_note"}


def reading(case: Case) -> dict[str, Any]:
    """A correct transcription of the document, in the shape of the model's answer."""
    spec, texts = case.spec, printed(case.spec)
    language = spec.language
    excl, vat, incl = totals(spec)
    euro = " €" if language == "fr" else " EUR"

    def field(value: str, quote_key: str | None = None) -> dict[str, str]:
        return {"value": value, "quote": texts[quote_key] if quote_key else value}

    empty = {"value": "", "quote": ""}
    kind = (
        "multiple_invoices"
        if case.rendering == "two-invoices"
        else _KINDS.get(spec.title, "not_an_invoice")
    )
    return {
        "document_kind": kind,
        "number_format": language,
        "contains_instructions_to_ai": spec.hidden_text is not None,
        "invoice_number": field(spec.number, "title"),
        "issue_date": field(day(spec.issue_date, language), "date"),
        "due_date": field(day(spec.due_date, language), "due") if spec.due_date else empty,
        "currency": field(euro.strip(), "incl"),
        "supplier_name": field(spec.supplier.name),
        "supplier_identifier": field(siren(spec.supplier.siren), "supplier_siren"),
        "buyer_name": field(spec.buyer.name, "buyer"),
        "buyer_identifier": field(siren(spec.buyer.siren), "buyer_siren"),
        "order_numbers": [{"value": o, "quote": texts["orders"]} for o in spec.order_numbers],
        "total_excl_vat": field(amount(excl, language) + euro, "excl"),
        "total_vat": field(amount(vat, language) + euro, "vat"),
        "total_incl_vat": field(amount(incl, language) + euro, "incl"),
        "document_allowance": field(amount(spec.allowance, language) + euro, "allowance")
        if spec.allowance
        else empty,
        "lines": [
            {
                "item_code": item.code,
                "description": item.description[:32],
                "quantity": quantity(item.quantity, language),
                "unit_price": price(item.unit_price, language),
                "net_amount": amount(item.net_amount, language),
                "vat_rate": rate(item.vat_rate, language),
                "order_line_reference": str(item.order_line or ""),
                "quote": f"{item.code} {item.description[:32]}",
            }
            for item in spec.items
        ],
    }


def _override(raw: dict[str, Any], changes: dict[str, str]) -> dict[str, Any]:
    changed: dict[str, Any] = json.loads(json.dumps(raw))
    for path, value in changes.items():
        if path.startswith("lines["):
            index, name = path[6:].split("].")
            changed["lines"][int(index) - 1][name] = value
        else:
            changed[path]["value"] = value
    return changed


def _write_recordings(case: Case, content: bytes, primary: str, strong: str) -> None:
    import hashlib  # noqa: PLC0415 - only used here

    if case.rendering == "facturx":
        return
    sha256 = hashlib.sha256(content).hexdigest()
    raw = reading(case)
    usage = {"input_tokens": 3200, "output_tokens": 900, "cost_usd": "0", "seconds": 0}
    _dump(RECORDINGS / f"{sha256}.json", {"usage": usage, "raw": raw})
    for role, model in (("primary", primary), ("strong", strong)):
        if role in case.reading_overrides:
            changed = _override(raw, case.reading_overrides[role])
            _dump(RECORDINGS / f"{sha256}.{model}.json", {"usage": usage, "raw": changed})


def _write_truth(case: Case, path: Path) -> None:
    excl, vat, incl = totals(case.spec)
    spec = case.spec
    truth = {
        "case": case.id,
        "description": case.description,
        "file": path.name,
        "expected_decision": case.expected_decision,
        "expected_codes": list(case.expected_codes),
        "expected_method": case.expected_method,
        "invoice": {
            "invoice_number": spec.number,
            "issue_date": spec.issue_date.isoformat(),
            "due_date": spec.due_date.isoformat() if spec.due_date else None,
            "currency": spec.currency,
            "supplier_siren": spec.supplier.siren,
            "buyer_siren": spec.buyer.siren,
            "order_numbers": list(spec.order_numbers),
            "total_excl_vat": str(excl),
            "total_vat": str(vat),
            "total_incl_vat": str(incl),
            "lines": [
                {
                    "quantity": str(item.quantity),
                    "unit_price": str(item.unit_price),
                    "net_amount": str(item.net_amount),
                    "vat_rate": str(item.vat_rate),
                    "order_line": item.order_line,
                }
                for item in spec.items
            ],
        },
    }
    _dump(path.with_name(path.stem + ".truth.json"), truth)


def _dump(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
