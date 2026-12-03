# SPDX-License-Identifier: Apache-2.0
"""One way to create every Lambda: Python 3.12 ARM64, own log group, own role (inline policies),
X-Ray, and the cdk-nag acknowledgements that apply to all of them."""

from __future__ import annotations

from pathlib import Path

from aws_cdk import Acknowledgment, Duration, RemovalPolicy, Validations
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sqs as sqs
from constructs import Construct

from docval_infra.config import EnvConfig

GEO_PREFIXES = ("us", "eu", "apac", "global")


def bedrock_model_resources(model_id: str, region: str, account: str) -> list[str]:
    """ARNs InvokeModel needs: the inference profile (if any) and the base model in any region,
    because the profile routes to the region with capacity."""
    head, _, rest = model_id.partition(".")
    if head in GEO_PREFIXES and rest:
        return [
            f"arn:aws:bedrock:{region}:{account}:inference-profile/{model_id}",
            f"arn:aws:bedrock:*::foundation-model/{rest}*",
        ]
    return [f"arn:aws:bedrock:{region}::foundation-model/{model_id}"]


BOUNDARY_SERVICES = (
    "dynamodb",
    "s3",
    "kms",
    "ssm",
    "secretsmanager",
    "textract",
    "bedrock",
    "events",
    "states",
    "logs",
    "xray",
    "sqs",
)


def permission_boundary(scope: Construct, c: EnvConfig, suffix: str) -> iam.ManagedPolicy:
    """Optional permission boundary of the Lambda roles of one stack (`iam.permission_boundary`).
    It caps what a role can ever do, even if someone later attaches a broader policy: only the
    services this project uses, and never IAM, Organizations or account changes."""
    boundary = iam.ManagedPolicy(
        scope,
        "LambdaBoundary",
        managed_policy_name=c.resource_name(f"lambda-boundary-{suffix}"),
        description="Permission boundary of the doc-validator Lambda roles",
        statements=[
            iam.PolicyStatement(
                sid="AllowedServices",
                actions=[f"{service}:*" for service in BOUNDARY_SERVICES],
                resources=["*"],
            ),
            iam.PolicyStatement(
                sid="NeverIamOrAccount",
                effect=iam.Effect.DENY,
                actions=["iam:*", "organizations:*", "account:*"],
                resources=["*"],
            ),
        ],
    )
    reason = (
        "Permission boundary: a ceiling, not a grant. Each role's own inline policy stays "
        "least-privilege; the boundary only allows the services this project uses."
    )
    Validations.of(boundary).acknowledge(
        *(
            Acknowledgment(id=f"AwsSolutions::AwsSolutions-IAM5[{what}]", reason=reason)
            for what in ("Resource::*", *(f"Action::{s}:*" for s in BOUNDARY_SERVICES))
        )
    )
    return boundary


def python_function(
    scope: Construct,
    cid: str,
    *,
    name: str,
    description: str,
    code: Path,
    handler: str,
    env: dict[str, str],
    memory: int = 512,
    timeout: Duration | None = None,
    dlq: sqs.IQueue | None = None,
    statements: list[iam.PolicyStatement] = (),  # type: ignore[assignment]
    log_retention: logs.RetentionDays = logs.RetentionDays.ONE_MONTH,
    reserved_concurrency: int | None = None,
    boundary: iam.IManagedPolicy | None = None,
) -> lambda_.Function:
    log_group = logs.LogGroup(
        scope,
        f"{cid}Logs",
        log_group_name=f"/aws/lambda/{name}",
        retention=log_retention,
        removal_policy=RemovalPolicy.DESTROY,
    )
    role = iam.Role(
        scope,
        f"{cid}Role",
        assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        description=f"{name}: execution role (inline policies, least privilege)",
    )
    role.add_to_principal_policy(
        iam.PolicyStatement(
            sid="Logs",
            actions=["logs:CreateLogStream", "logs:PutLogEvents"],
            resources=[log_group.log_group_arn],
        )
    )
    for st in statements:
        role.add_to_principal_policy(st)
    if boundary is not None:
        iam.PermissionsBoundary.of(role).apply(boundary)
    fn = lambda_.Function(
        scope,
        cid,
        function_name=name,
        description=description,
        runtime=lambda_.Runtime.PYTHON_3_12,
        architecture=lambda_.Architecture.ARM_64,
        code=lambda_.Code.from_asset(str(code)),
        handler=handler,
        memory_size=memory,
        timeout=timeout or Duration.seconds(30),
        environment=env,
        role=role,
        log_group=log_group,
        tracing=lambda_.Tracing.ACTIVE,
        dead_letter_queue=dlq,
        retry_attempts=2 if dlq else None,
        max_event_age=Duration.hours(1) if dlq else None,
        reserved_concurrent_executions=reserved_concurrency,
    )
    Validations.of(fn).acknowledge(
        Acknowledgment(id="AwsSolutions-L1", reason="Python 3.12 is the validated project runtime.")
    )
    acknowledge_wildcards(
        role, {"*": "X-Ray (PutTraceSegments) does not support resource-level permissions."}
    )
    return fn


def acknowledge_wildcards(role: iam.IRole, reasons: dict[str, str]) -> None:
    for resource, reason in reasons.items():
        Validations.of(role).acknowledge(
            Acknowledgment(
                id=f"AwsSolutions::AwsSolutions-IAM5[Resource::{resource}]", reason=reason
            )
        )


def dlq(scope: Construct, cid: str, name: str) -> sqs.Queue:
    queue = sqs.Queue(
        scope,
        cid,
        queue_name=name,
        encryption=sqs.QueueEncryption.SQS_MANAGED,
        enforce_ssl=True,
        retention_period=Duration.days(14),
    )
    Validations.of(queue).acknowledge(
        Acknowledgment(id="AwsSolutions-SQS3", reason="This queue IS a dead-letter queue.")
    )
    return queue
