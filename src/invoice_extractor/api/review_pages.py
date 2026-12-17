"""Review pages: a person compares the reading with the document, corrects it, approves it."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from invoice_extractor.api.dependencies import App, Reviewer
from invoice_extractor.api.files import original_file
from invoice_extractor.api.schemas import DocumentDetail, DocumentSummary
from invoice_extractor.api.security import form_token, form_token_matches
from invoice_extractor.domain.model import DocumentKind, ExtractedInvoice, Line, Party, Source
from invoice_extractor.persistence.repository import ConcurrentChangeError
from invoice_extractor.persistence.tables import Status
from invoice_extractor.review import ReviewRefusedError

router = APIRouter(prefix="/review", include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals["status_label"] = {
    Status.QUEUED: "en attente",
    Status.PROCESSING: "en lecture",
    Status.NEEDS_REVIEW: "à vérifier",
    Status.READY: "prête",
    Status.SENDING: "envoi au hub",
    Status.EXPORTED: "dans le hub",
    Status.REJECTED: "refusée",
    Status.FAILED: "échec",
}


@router.get("", response_class=HTMLResponse)
def review_list(request: Request, app: App, user: Reviewer) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "list.html",
        {
            "user": user,
            "to_review": [
                DocumentSummary.of(r) for r in app.repository.search(Status.NEEDS_REVIEW, 200)
            ],
            "recent": [DocumentSummary.of(r) for r in app.repository.search(None, 50)],
        },
    )


@router.get("/{document_id}", response_class=HTMLResponse)
def review_page(
    request: Request, app: App, user: Reviewer, document_id: str, error: str = ""
) -> HTMLResponse:
    detail = DocumentDetail.of(app.repository.get(document_id))
    return templates.TemplateResponse(
        request,
        "detail.html",
        {
            "user": user,
            "doc": detail,
            "invoice": detail.invoice,
            "error": error,
            "token": form_token(app.settings.secret_key.get_secret_value(), user, document_id),
            "kinds": [k.value for k in DocumentKind],
        },
    )


@router.get("/{document_id}/file")
def review_file(app: App, _: Reviewer, document_id: str) -> Response:
    return original_file(app, document_id)


@router.post("/{document_id}")
async def review_action(request: Request, app: App, user: Reviewer, document_id: str) -> Response:
    form = {k: str(v) for k, v in (await request.form()).items()}
    secret = app.settings.secret_key.get_secret_value()
    if not form_token_matches(secret, user, document_id, form.get("token", "")):
        raise HTTPException(403, "The form has expired; reload the page")
    version = int(form.get("version", "-1")) if form.get("version", "").isdigit() else -1
    action = form.get("action", "")
    comment = form.get("comment") or None
    try:
        if action in ("save", "approve"):
            invoice = invoice_from_form(form)
            row = await run_in_threadpool(app.review.correct, document_id, version, invoice, user)
            if action == "approve":
                await run_in_threadpool(app.review.approve, document_id, row.version, user, comment)
        elif action == "reject":
            await run_in_threadpool(
                app.review.reject, document_id, version, user, comment or "Rejected in review"
            )
        else:
            raise HTTPException(400, "Unknown action")
    except (FormError, ReviewRefusedError, ConcurrentChangeError) as e:
        message = (
            str(e)
            if not isinstance(e, ConcurrentChangeError)
            else ("Someone else changed the document; it was reloaded")
        )
        target = request.url_for("review_page", document_id=document_id)
        return RedirectResponse(target.include_query_params(error=message), status_code=303)
    return RedirectResponse(
        request.url_for("review_page", document_id=document_id), status_code=303
    )


class FormError(ValueError):
    """A value typed in the review form cannot be read."""


def invoice_from_form(form: dict[str, str]) -> ExtractedInvoice:
    """The invoice as the reviewer typed it. Amounts accept a comma or a point as decimal mark."""
    lines: list[Line] = []
    for index in range(1, int(form.get("line_count", "0")) + 2):
        prefix = f"line-{index}-"
        values = {name: form.get(prefix + name, "").strip() for name in _LINE_FIELDS}
        if not any(values.values()):
            continue
        lines.append(
            Line(
                line_number=len(lines) + 1,
                item_code=values["item_code"] or None,
                description=values["description"] or None,
                quantity=_decimal(values["quantity"], f"line {index} quantity"),
                unit_price=_decimal(values["unit_price"], f"line {index} price"),
                net_amount=_decimal(values["net_amount"], f"line {index} amount"),
                vat_rate=_decimal(values["vat_rate"], f"line {index} VAT rate"),
                order_line=_integer(values["order_line"], f"line {index} order line"),
            )
        )
    try:
        kind = DocumentKind(form.get("kind", DocumentKind.INVOICE.value))
        source = Source(form.get("source", Source.LLM.value))
    except ValueError as e:
        raise FormError("Unknown document kind or source") from e
    return ExtractedInvoice(
        kind=kind,
        source=source,
        invoice_number=form.get("invoice_number", "").strip() or None,
        issue_date=_date(form.get("issue_date", ""), "issue date"),
        due_date=_date(form.get("due_date", ""), "due date"),
        currency=form.get("currency", "").strip().upper() or None,
        supplier=Party(
            name=form.get("supplier_name", "").strip() or None,
            siren=form.get("supplier_siren", "").replace(" ", "") or None,
        ),
        buyer=Party(
            name=form.get("buyer_name", "").strip() or None,
            siren=form.get("buyer_siren", "").replace(" ", "") or None,
        ),
        order_numbers=tuple(
            o.strip() for o in form.get("order_numbers", "").split(",") if o.strip()
        ),
        lines=tuple(lines),
        total_excl_vat=_decimal(form.get("total_excl_vat", ""), "total excluding VAT"),
        total_vat=_decimal(form.get("total_vat", ""), "VAT"),
        total_incl_vat=_decimal(form.get("total_incl_vat", ""), "total including VAT"),
        document_allowance=_decimal(form.get("document_allowance", ""), "discount"),
    )


_LINE_FIELDS = (
    "item_code",
    "description",
    "quantity",
    "unit_price",
    "net_amount",
    "vat_rate",
    "order_line",
)


def _decimal(text: str, label: str) -> Decimal | None:
    cleaned = text.replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation as e:
        raise FormError(f"{label}: {text!r} is not a number") from e


def _integer(text: str, label: str) -> int | None:
    if not text:
        return None
    if not text.isdigit():
        raise FormError(f"{label}: {text!r} is not a whole number")
    return int(text)


def _date(text: str, label: str) -> date | None:
    if not text.strip():
        return None
    try:
        return date.fromisoformat(text.strip())
    except ValueError as e:
        raise FormError(f"{label}: {text!r} is not a date") from e
