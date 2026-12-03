# SPDX-License-Identifier: Apache-2.0
import hashlib
import random

import pytest

from docval.fastgate import Verdict, fast_gate
from eval.generator import documents, negatives
from eval.generator.spec import (
    CONTROL_PLAN,
    NO_CONTENT_PLAN,
    SPLITS,
    BuildCtx,
    Category,
    ManifestEntry,
)
from eval.runner.__main__ import OracleOcr, check_samples
from eval.runner.metrics import Prediction, evaluate, wilson


def ctx(key: str, split: str = "dev") -> BuildCtx:
    spec = SPLITS[split]
    return BuildCtx(random.Random(f"{spec.seed}/{key}"), spec.variant, f"{split}/{key}")


@pytest.mark.parametrize("sub", ["blank_scan_noise", "empty_form_scan", "photo_pet", "meme"])
def test_no_content_builders_are_reproducible(sub):
    a = negatives.build_no_content(ctx(sub), sub, 1).data
    b = negatives.build_no_content(ctx(sub), sub, 1).data
    assert hashlib.sha256(a).digest() == hashlib.sha256(b).digest()


@pytest.mark.parametrize("sub", ["ctrl_native", "ctrl_scanned", "ctrl_blank_backside"])
def test_control_builders_are_reproducible(sub):
    a = negatives.build_control(ctx(sub), sub, 1).data
    assert a == negatives.build_control(ctx(sub), sub, 1).data


def test_every_planned_subcategory_has_a_builder():
    for sub in NO_CONTENT_PLAN:
        assert negatives.build_no_content(ctx(sub), sub, 0).data is not None
    for sub in CONTROL_PLAN:
        assert negatives.build_control(ctx(sub), sub, 0).data


def test_blank_backside_reports_the_inserted_pages():
    built = negatives.build_control(ctx("bb"), "ctrl_blank_backside", 0)
    r = fast_gate(built.data, ocr=OracleOcr(built.ocr_texts))
    assert r.verdict is Verdict.PASS
    assert r.blank_pages == built.blank_pages


def test_wilson_interval():
    lo, hi = wilson(95, 100)
    assert 0.88 < lo < 0.95 < hi < 0.99
    assert wilson(0, 0) == (0.0, 0.0)


def _entry(id_, category, **kw):
    return ManifestEntry(
        id=id_,
        file=f"files/{id_}.pdf",
        sha256="0" * 64,
        category=category,
        subcategory=kw.pop("sub", "s"),
        **kw,
    )


def test_evaluate_and_gate():
    entries = [
        _entry("a", Category.NO_CONTENT, expected_reason="BLANK"),
        _entry("b", Category.NO_CONTENT, expected_reason="EMPTY_FORM"),
        _entry("m", Category.NO_CONTENT, expected_reason="NOT_DOCUMENT", fastgate_detectable=False),
        _entry("c", Category.CONTROL, blank_pages=[2]),
        _entry("u", Category.UNREADABLE),
    ]
    preds = {
        "a": Prediction("a", "NO_CONTENT", "BLANK"),
        "b": Prediction("b", "NO_CONTENT", "BLANK"),
        "m": Prediction("m", "PASS"),
        "c": Prediction("c", "PASS", blank_pages=(2,)),
        "u": Prediction("u", "UNREADABLE"),
    }
    r = evaluate(entries, preds)
    assert (r.detected, r.no_content, r.reason_ok, r.blank_pages_ok) == (2, 2, 1, 1)
    assert r.passes(0.95)
    preds["c"] = Prediction("c", "NO_CONTENT", "BLANK")
    assert not evaluate(entries, preds).passes(0.95)  # a false rejection blocks the gate


def test_check_samples(tmp_path):
    form = documents.FORMS[0]
    (tmp_path / "SUPPLIER" / "TEMPLATE").mkdir(parents=True)
    (tmp_path / "SUPPLIER" / "EXAMPLE").mkdir(parents=True)
    rng = random.Random(1)
    (tmp_path / "SUPPLIER/TEMPLATE/empty.pdf").write_bytes(documents.form_pdf(form, rng)[0])
    (tmp_path / "SUPPLIER/EXAMPLE/filled.pdf").write_bytes(
        documents.form_pdf(form, rng, filled=True)[0]
    )
    from docval.fastgate import FastGateSettings

    result = check_samples(tmp_path, "oracle", FastGateSettings())
    assert result == {"templates": 1, "examples": 1, "failures": []}


ADVERSARIAL_SUBS = ["near_white_text", "pixel_noise", "perturbed_template", "doc_like_image"]


@pytest.mark.parametrize("sub", ADVERSARIAL_SUBS)
def test_adversarial_builders_are_reproducible(sub):
    a = negatives.build_no_content(ctx(sub, "adversarial"), sub, 1).data
    assert a == negatives.build_no_content(ctx(sub, "adversarial"), sub, 1).data


def test_adversarial_split_manifest_and_informational_runner(tmp_path):
    from eval.generator.__main__ import generate_split
    from eval.generator.__main__ import main as generate_main
    from eval.generator.spec import ADVERSARIAL_PLAN, DEFAULT_SPLITS
    from eval.runner.__main__ import main as run_main

    entries = generate_split("adversarial", tmp_path)
    assert len(entries) == sum(c for _, c, _ in ADVERSARIAL_PLAN.values())
    counts = {s: sum(e.subcategory == s for e in entries) for s in ADVERSARIAL_PLAN}
    assert counts == {s: c for s, (_, c, _) in ADVERSARIAL_PLAN.items()}
    assert (tmp_path / "adversarial" / "manifest.jsonl").exists()
    assert DEFAULT_SPLITS == ("dev", "test")
    report = tmp_path / "reports"
    argv = ["--split", "adversarial", "--dataset", str(tmp_path), "--report", str(report)]
    assert run_main(argv) == 0
    assert (report / "fastgate-adversarial.json").exists()
    # `--split all` never produces the adversarial split
    all_dir = tmp_path / "all"
    assert generate_main(["--split", "all", "--out", str(all_dir)]) == 0
    assert sorted(p.name for p in all_dir.iterdir()) == ["dev", "test"]
