# SPDX-License-Identifier: Apache-2.0
"""Reads the CloudFormation outputs of the deployed stacks (shared by the scripts)."""

from __future__ import annotations

import boto3

from docval_infra.config import EnvConfig, assert_account


def session_for(cfg: EnvConfig) -> boto3.Session:
    session = boto3.Session(region_name=cfg.region)
    assert_account(cfg, session.client("sts").get_caller_identity()["Account"])
    return session


def outputs(session: boto3.Session, stack_name: str) -> dict[str, str]:
    stack = session.client("cloudformation").describe_stacks(StackName=stack_name)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
