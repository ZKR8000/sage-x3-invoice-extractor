"""The JSON API: upload documents, follow them, correct, approve or reject them."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import JSONResponse, Response

from invoice_extractor.api.dependencies import App, Clerk
from invoice_extractor.api.files import original_file
from invoice_extractor.api.problems import problem
from invoice_extractor.api.schemas import (
    Approval,
    Correction,
    DocumentDetail,
    DocumentSummary,
    Rejection,
    UploadAnswer,
)
from invoice_extractor.export.ubl import IncompleteInvoiceError, to_ubl
from invoice_extractor.persistence.repository import invoice_of
from invoice_extractor.persistence.tables import Status
from invoice_extractor.reading.document import RejectedFileError, inspect

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


@router.post("", status_code=202, response_model=UploadAnswer)
def upload(app: App, user: Clerk, file: Annotated[UploadFile, File()]) -> Any:
    """Accepts a PDF, PNG or JPEG. The same file uploaded twice is the same document."""
    content = file.file.read(app.limits.max_bytes + 1)
    try:
        document = inspect(content, app.limits)
    except RejectedFileError as e:
        return problem(422, "rejected-file", "File refused", str(e), code=e.code)
    app.storage.save(document.sha256, document.content)
    row, duplicate = app.repository.add(
        document, file.filename or "document", user.username, app.clock()
    )
    answer = UploadAnswer(id=row.id, status=row.status, duplicate=duplicate)
    return JSONResponse(
        answer.model_dump(mode="json"),
        status_code=200 if duplicate else 202,
        headers={"Location": f"/api/v1/documents/{row.id}"},
    )


@router.get("", response_model=list[DocumentSummary])
def documents(
    app: App,
    _: Clerk,
    status: Status | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[DocumentSummary]:
    return [DocumentSummary.of(row) for row in app.repository.search(status, limit)]


@router.get("/{document_id}", response_model=DocumentDetail)
def document(app: App, _: Clerk, document_id: str) -> DocumentDetail:
    return DocumentDetail.of(app.repository.get(document_id))


@router.get("/{document_id}/file")
def original(app: App, _: Clerk, document_id: str) -> Response:
    return original_file(app, document_id)


@router.get("/{document_id}/ubl")
def ubl(app: App, _: Clerk, document_id: str) -> Response:
    invoice = invoice_of(app.repository.get(document_id))
    if invoice is None:
        return problem(409, "nothing-read", "Nothing read", "The document has no invoice yet")
    try:
        return Response(to_ubl(invoice), media_type="application/xml")
    except IncompleteInvoiceError as e:
        return problem(409, "incomplete-invoice", "Incomplete invoice", str(e))


@router.put("/{document_id}/invoice", response_model=DocumentDetail)
def correct(app: App, user: Clerk, document_id: str, body: Correction) -> DocumentDetail:
    return DocumentDetail.of(
        app.review.correct(document_id, body.version, body.invoice, user.username)
    )


@router.post("/{document_id}/approve", response_model=DocumentDetail)
def approve(app: App, user: Clerk, document_id: str, body: Approval) -> DocumentDetail:
    return DocumentDetail.of(
        app.review.approve(document_id, body.version, user.username, body.comment)
    )


@router.post("/{document_id}/reject", response_model=DocumentDetail)
def reject(app: App, user: Clerk, document_id: str, body: Rejection) -> DocumentDetail:
    return DocumentDetail.of(
        app.review.reject(document_id, body.version, user.username, body.reason)
    )


@router.post("/{document_id}/retry", status_code=204)
def retry(app: App, _: Clerk, document_id: str) -> Response:
    app.review.retry(document_id)
    return Response(status_code=204)
