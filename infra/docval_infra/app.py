# SPDX-License-Identifier: Apache-2.0
"""Stack composition, standard tags and cdk-nag."""

from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
from cdk_nag import AwsSolutionsChecks
from constructs import Construct

from docval_infra.alerts_stack import AlertsStack
from docval_infra.api_stack import ApiStack
from docval_infra.config import ConfigError, EnvConfig
from docval_infra.events_stack import EventsStack
from docval_infra.knowledge_stack import KnowledgeStack
from docval_infra.portal_stack import PortalStack
from docval_infra.processing_stack import ProcessingStack
from docval_infra.storage_stack import StorageStack
from docval_infra.trail_stack import TrailStack

ROOT = Path(__file__).resolve().parents[2]
LAMBDA_BUILD_DIR = ROOT / "infra" / "build" / "lambda"
# api: service API + workflow · auth: OIDC authorizer · fastgate: FastGate + admin · agent: Strands
LAMBDA_PACKAGES = ("api", "auth", "fastgate", "agent")


def default_code_dirs() -> dict[str, Path]:
    dirs = {name: LAMBDA_BUILD_DIR / name for name in LAMBDA_PACKAGES}
    missing = [n for n, d in dirs.items() if not (d / "docval").is_dir()]
    if missing:
        raise ConfigError(
            f"Missing Lambda packages ({', '.join(missing)}). Run `make build-lambdas`."
        )
    return dirs


def add_stacks(
    scope: Construct, config: EnvConfig, dirs: dict[str, Path], env: cdk.Environment | None = None
) -> dict[str, cdk.Stack]:
    """The solution stacks. `scope` is the App (direct mode) or the pipeline Stage.
    Explicit `stack_name`: the pipeline updates the same stacks as `make deploy`."""
    c = config

    def props(name: str, description: str) -> dict:
        return {
            "stack_name": c.resource_name(name),
            "env": env,
            "description": f"doc-validator ({c.env_name}): {description}",
            "termination_protection": c.storage.removal == "retain",
        }

    stacks: dict[str, cdk.Stack] = {}
    portal_origin = None
    if c.portal.enabled:
        portal = PortalStack(
            scope,
            c.resource_name("portal"),
            config=c,
            **props("portal", "admin portal (private S3 + CloudFront OAC)"),
        )
        stacks["portal"] = portal
        portal_origin = portal.origin
    storage = StorageStack(
        scope,
        c.resource_name("storage"),
        config=c,
        extra_origins=[portal_origin] if portal_origin else None,
        **props("storage", "documents, samples, records (encrypted)"),
    )
    bus = EventsStack(
        scope,
        c.resource_name("events"),
        config=c,
        key=storage.key,
        **props("events", "idp-events bus and audit rule"),
    )
    kb = None
    if c.knowledge_base.enabled:
        kb = KnowledgeStack(
            scope,
            c.resource_name("knowledge"),
            config=c,
            samples=storage.samples,
            key=storage.key,
            **props("knowledge", "Bedrock KB (S3 Vectors)"),
        )
        kb.add_stack_dependency(storage)
    kb_ids = (
        {"knowledge_base_id": kb.knowledge_base_id, "knowledge_base_arn": kb.knowledge_base_arn}
        if kb
        else {}
    )
    processing = ProcessingStack(
        scope,
        c.resource_name("processing"),
        config=c,
        documents=storage.documents,
        samples=storage.samples,
        table=storage.table,
        config_table=storage.config_table,
        key=storage.key,
        bus=bus.bus,
        code_dirs=dirs,
        **kb_ids,
        **props("processing", "FastGate, screening and the request workflow"),
    )
    processing.add_stack_dependency(storage)
    processing.add_stack_dependency(bus)
    api = ApiStack(
        scope,
        c.resource_name("api"),
        config=c,
        table=storage.table,
        config_table=storage.config_table,
        documents=storage.documents,
        samples=storage.samples,
        key=storage.key,
        bus=bus.bus,
        auth_secret=storage.auth_secret,
        state_machine=processing.state_machine,
        code_dirs=dirs,
        portal_origin=portal_origin,
        **kb_ids,
        **({"data_source_id": kb.data_source_id} if kb else {}),
        **props("api", "REST API with WAF, OIDC and Cognito authorizers"),
    )
    api.add_stack_dependency(processing)
    if c.alerts.enabled:
        alerts = AlertsStack(
            scope,
            c.resource_name("alerts"),
            config=c,
            reader_role_arn=api.admin_auth_fn.role.role_arn,  # type: ignore[union-attr]
            **props("alerts", "alerts: topic, rules and alarms"),
        )
        alerts.add_stack_dependency(api)
        stacks["alerts"] = alerts
    if c.cloudtrail.create:
        stacks["trail"] = TrailStack(
            scope,
            c.resource_name("trail"),
            config=c,
            **props("trail", "CloudTrail (management events) + private bucket"),
        )
    if "portal" in stacks:
        storage.add_stack_dependency(stacks["portal"])
        api.add_stack_dependency(stacks["portal"])
    stacks |= {"storage": storage, "events": bus, "processing": processing, "api": api}
    if kb:
        stacks["knowledge"] = kb
    if c.examples.enabled:
        from docval_infra.examples_stack import NotificationConsumerStack

        stacks["examples"] = NotificationConsumerStack(
            scope,
            c.resource_name("examples"),
            config=c,
            bus=bus.bus,
            **props("examples", "EXAMPLE notification consumer (not for production)"),
        )
        stacks["examples"].add_stack_dependency(bus)
    return stacks


def govern(scope: Construct, config: EnvConfig, *, nag: bool = True) -> None:
    """Standard tags and cdk-nag (unacknowledged findings fail the synth)."""
    for key, value in config.all_tags.items():
        cdk.Tags.of(scope).add(key, value)
    if nag:
        cdk.Validations.of(scope).add_plugins(AwsSolutionsChecks(scope))


def build_app(
    app: cdk.App, config: EnvConfig, code_dirs: dict[str, Path] | None = None
) -> dict[str, cdk.Stack]:
    env = cdk.Environment(account=config.account, region=config.region)
    dirs = code_dirs or default_code_dirs()
    if config.pipeline.enabled:
        from docval_infra.pipeline_stack import PipelineStack

        pipeline = PipelineStack(
            app, config.resource_name("pipeline"), config=config, code_dirs=dirs, env=env
        )
        stacks: dict[str, cdk.Stack] = {"pipeline": pipeline, **pipeline.stage_stacks}
    else:
        stacks = add_stacks(app, config, dirs, env)
    govern(app, config)
    return stacks
