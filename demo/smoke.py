"""Uploads every document of the evaluation set to a running extractor and checks each decision.

    python demo/smoke.py [http://localhost:8090]

Standard library only, so that it runs anywhere. The API must accept the call without a token
(EXTRACTOR_AUTH=disabled, as in docker-compose.yml).
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
import uuid
from pathlib import Path

DATASET = Path(__file__).parent.parent / "evaluation" / "dataset"
STATUS_OF = {"send": "ready", "review": "needs_review", "reject": "rejected"}
WAITING = {"queued", "processing"}


def call(url: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> object:
    request = urllib.request.Request(url, data=data, headers=headers or {})  # noqa: S310
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        return json.load(response)


def upload(base: str, path: Path) -> str:
    boundary = uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    )
    body = head.encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    answer = call(
        f"{base}/api/v1/documents",
        body,
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    return str(answer["id"])  # type: ignore[index]


def main() -> int:
    base = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://localhost:8090"
    expected: dict[str, tuple[str, str]] = {}
    for truth_path in sorted(DATASET.glob("*.truth.json")):
        truth = json.loads(truth_path.read_text(encoding="utf-8"))
        document_id = upload(base, DATASET / truth["file"])
        expected[document_id] = (truth["case"], STATUS_OF[truth["expected_decision"]])
    deadline = time.monotonic() + 120
    statuses: dict[str, str] = {}
    while time.monotonic() < deadline:
        statuses = {
            d: str(call(f"{base}/api/v1/documents/{d}")["status"])  # type: ignore[index]
            for d in expected
        }
        if not WAITING & set(statuses.values()):
            break
        time.sleep(1)
    wrong = 0
    for document_id, (case, status) in expected.items():
        got = statuses.get(document_id, "?")
        mark = "ok" if got == status else "WRONG"
        wrong += got != status
        print(f"{mark:5} {case:24} expected {status:12} got {got}")
    print(f"{len(expected) - wrong}/{len(expected)} documents as expected")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
