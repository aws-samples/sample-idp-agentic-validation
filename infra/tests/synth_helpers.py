# SPDX-License-Identifier: Apache-2.0
"""Synth of the app with a test config (copy of example.yaml) and empty Lambda packages."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import aws_cdk as cdk
from aws_cdk.assertions import Template

from docval_infra.app import LAMBDA_PACKAGES, build_app
from docval_infra.config import CONFIG_DIR, load_config

CDK_CONTEXT = json.loads((CONFIG_DIR.parent / "cdk.json").read_text())["context"]


def dummy_code_dirs(base: Path) -> dict[str, Path]:
    dirs = {}
    for name in LAMBDA_PACKAGES:
        d = base / "lambda" / name / "docval"
        d.mkdir(parents=True, exist_ok=True)
        (d / "__init__.py").write_text("")
        dirs[name] = d.parent
    return dirs


def synth_app(tmp_path: Path, replace=()) -> dict[str, cdk.Stack]:
    text = (CONFIG_DIR / "example.yaml").read_text()
    for old, new in replace:
        assert old in text, old
        text = text.replace(old, new)
    (tmp_path / "t.yaml").write_text(text)
    cfg = load_config("t", tmp_path)
    app = cdk.App(context=CDK_CONTEXT)  # same feature flags as `cdk synth`
    stacks = build_app(app, cfg, dummy_code_dirs(tmp_path))
    app.synth()  # runs the validations (cdk-nag): unacknowledged findings fail here
    return stacks


def template(stack: cdk.Stack) -> Template:
    return Template.from_stack(stack)


def statements(tpl: Template) -> list[dict]:
    out = []
    for policy in tpl.find_resources("AWS::IAM::Policy").values():
        out += policy["Properties"]["PolicyDocument"]["Statement"]
    return out


def actions_of(st: dict) -> list[str]:
    a = st["Action"]
    return a if isinstance(a, list) else [a]


def resources_of(st: dict) -> list:
    r = st.get("Resource", [])
    return r if isinstance(r, list) else [r]


def _copy(src: Path, dst: Path) -> None:  # pragma: no cover - helper for manual debugging
    shutil.copytree(src, dst)
