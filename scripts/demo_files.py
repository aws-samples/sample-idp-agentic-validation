# SPDX-License-Identifier: Apache-2.0
"""Synthetic PDFs of the curl demo: an SME credit application (no real data).

    uv run --all-packages python scripts/demo_files.py      (or `make demo-files`)

Writes examples/curl-demo/files/: the 7 documents of the request and, in samples/, the template
and examples the seed uploads to the portal (they are different files from the request ones).
"""

from __future__ import annotations

import io
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # `eval` lives at the project root

from eval.generator import documents, images, negatives, pdfkit  # noqa: E402
from eval.generator.spec import SPLITS, BuildCtx  # noqa: E402

OUT = ROOT / "examples" / "curl-demo" / "files"
VARIANT = SPLITS["dev"].variant


def _pages(pages: list[list[str]]) -> bytes:
    buf = io.BytesIO()
    c = pdfkit.new_canvas(buf)
    for lines in pages:
        c.setFont("Helvetica", 10)
        y = 720
        for line in lines:
            c.drawString(72, y, line)
            y -= 18
        pdfkit.watermark(c)
        c.showPage()
    c.save()
    return buf.getvalue()


def _image(builder, seed: int) -> bytes:
    rng = random.Random(seed)
    return pdfkit.images_to_pdf([builder(rng, VARIANT)], quality=80, layout="letter_centered")


def build() -> dict[str, bytes]:
    blank = negatives.build_no_content(
        BuildCtx(random.Random(3), VARIANT, "demo/blank"), "blank_digital_1p"
    ).data
    form = documents.FORMS[0]
    return {
        "01-extracto-mayo.pdf": _pages(documents._statement(random.Random(11))),
        "02-informe-auditoria.pdf": _pages(documents._audit(random.Random(12))),
        "03-hoja-en-blanco.pdf": blank,
        "04-foto-gato.pdf": _image(images.photo_pet, 14),
        "05-meme.pdf": _image(images.meme, 15),
        "06-minuta-junta.pdf": _pages(documents._minutes(random.Random(16))),
        "07-registro-proveedor-vacio.pdf": documents.form_pdf(form, random.Random(17))[0],
        # samples for the portal (seed): the empty template and one filled example per type
        "samples/SUPPLIER_REGISTRATION/TEMPLATE/plantilla-registro.pdf": documents.form_pdf(
            form, random.Random(form.form_id)
        )[0],
        "samples/SUPPLIER_REGISTRATION/EXAMPLE/registro-lleno.pdf": documents.form_pdf(
            form, random.Random(21), filled=True
        )[0],
        "samples/ACCOUNT_STATEMENT/EXAMPLE/extracto-ejemplo.pdf": _pages(
            documents._statement(random.Random(22))
        ),
        "samples/AUDIT_REPORT/EXAMPLE/auditoria-ejemplo.pdf": _pages(
            documents._audit(random.Random(23))
        ),
        "samples/MEETING_MINUTES/EXAMPLE/minuta-ejemplo.pdf": _pages(
            documents._minutes(random.Random(24))
        ),
    }


def main() -> int:
    for name, data in build().items():
        path = OUT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    print(f"OK {len(list(OUT.rglob('*.pdf')))} synthetic PDFs in {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
