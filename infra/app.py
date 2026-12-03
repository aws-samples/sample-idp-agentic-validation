# SPDX-License-Identifier: Apache-2.0
"""CDK entry point.  cdk synth -c env=dev  →  infra/config/dev.yaml"""

import sys

import aws_cdk as cdk

from docval_infra.app import build_app
from docval_infra.config import ConfigError, load_config

app = cdk.App()
try:
    config = load_config(app.node.try_get_context("env"))
    build_app(app, config)
except ConfigError as exc:
    sys.exit(f"ERROR: {exc}")
app.synth()
