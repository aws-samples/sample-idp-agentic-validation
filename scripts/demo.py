# SPDX-License-Identifier: Apache-2.0
"""Local walkthrough without AWS: FastGate with an uploaded template, a request validated with the
deterministic agent, and the events each result would publish.

    uv run --all-packages python scripts/demo.py      (or `make demo`)
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # `eval` lives at the project root

from docval.agent import FakeAssessor  # noqa: E402
from docval.catalog import load_catalog_file  # noqa: E402
from docval.events import document_event  # noqa: E402
from docval.fastgate import fingerprint_from_pdf  # noqa: E402
from docval.settings import NotificationSettings  # noqa: E402
from docval.validate import RequestDocument, validate_request  # noqa: E402
from eval.generator import documents, negatives  # noqa: E402
from eval.generator.spec import SPLITS, BuildCtx  # noqa: E402


def main() -> int:
    catalog = load_catalog_file(ROOT / "examples" / "catalog" / "sample_catalog.yaml")
    rng = random.Random(7)
    form = documents.FORMS[0]
    template, _ = documents.form_pdf(form, rng)
    filled, _ = documents.form_pdf(form, rng, filled=True)
    statement, _ = documents.content_pdf(random.Random(3), "demo")
    ctx = BuildCtx(random.Random(1), SPLITS["dev"].variant, "demo/blank")
    blank = negatives.build_no_content(ctx, "blank_digital_multi").data
    fingerprint = fingerprint_from_pdf(template, f"{form.form_id}/template", "template.pdf")
    docs = [
        RequestDocument("DOC-01", "ACCOUNT_STATEMENT", statement),
        RequestDocument("DOC-02", "ACCOUNT_STATEMENT", blank),
        RequestDocument("DOC-03", "AUDIT_REPORT", template),
        RequestDocument("DOC-04", "AUDIT_REPORT", filled),
    ]
    results = validate_request(
        "DEMO-1",
        docs,
        catalog=catalog,
        assessor=FakeAssessor(catalog),
        ocr=None,
        fingerprints=(fingerprint,),
    )
    settings = NotificationSettings(channels=["ses", "whatsapp"], routes={"rejected": ["whatsapp"]})
    print("documento  estado               motivo        evento")
    for r in results:
        detail_type, detail = document_event(
            r, document_type=r.expected_type, settings=settings, live=False
        )
        reason = r.no_content_reason.value if r.no_content_reason else "-"
        print(
            f"{r.document_id:<10} {r.status.value:<20} {reason:<13} {detail_type} "
            f"channels={detail['channels']}"
        )
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump([r.model_dump(mode="json", by_alias=True) for r in results], f, indent=2)
    print(f"\nResultado completo (JSON): {f.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
