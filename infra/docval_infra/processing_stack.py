# SPDX-License-Identifier: Apache-2.0
"""ProcessingStack: FastGate on every upload, AI screening, and the request workflow.

    S3 Object Created (requests/) ──EventBridge──▶ FastGate ──(passes)──▶ document.screen ──▶ Screen
    submit ──▶ Step Functions: Prepare → Map(ValidateDocument) → Finalize
Results go to DynamoDB; events go to the `idp-events` bus.
"""

from __future__ import annotations

from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

from docval.events import INTERNAL_SOURCE, SCREEN_REQUESTED
from docval_infra.config import EnvConfig
from docval_infra.lambdas import (
    acknowledge_wildcards,
    bedrock_model_resources,
    dlq,
    permission_boundary,
    python_function,
)
from docval_infra.storage_stack import FINGERPRINTS_PREFIX, UPLOADS_PREFIX, WORK_PREFIX


def common_env(c: EnvConfig, *, documents, samples, table, config_table, key, bus) -> dict:
    return {
        "TABLE_NAME": table.table_name,
        "CONFIG_TABLE_NAME": config_table.table_name,
        "BUCKET_NAME": documents.bucket_name,
        "SAMPLES_BUCKET_NAME": samples.bucket_name,
        "KMS_KEY_ARN": key.key_arn,
        "RECORD_TTL_DAYS": str(c.storage.record_ttl_days),
        "FASTGATE_SETTINGS": c.fastgate_runtime.model_dump_json(),
        "MAX_UPLOAD_BYTES": str(c.storage.max_upload_bytes),
        "EVENT_BUS_NAME": bus.event_bus_name,
        "DOCVAL_LANGUAGE": c.language,
        "LOG_LEVEL": "INFO",
    }


class ProcessingStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        documents: s3.IBucket,
        samples: s3.IBucket,
        table: ddb.ITableV2,
        config_table: ddb.ITableV2,
        key: kms.IKey,
        bus: events.IEventBus,
        code_dirs: dict[str, Path],
        knowledge_base_id: str | None = None,
        knowledge_base_arn: str | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        boundary = permission_boundary(self, c, "processing") if c.iam.permission_boundary else None
        env = common_env(
            c,
            documents=documents,
            samples=samples,
            table=table,
            config_table=config_table,
            key=key,
            bus=bus,
        )
        default_bus = f"arn:aws:events:{self.region}:{self.account}:event-bus/default"
        # Literal ARNs (the names come from the config): stable ids for the cdk-nag acknowledgements
        docs_arn, samples_arn = (
            f"arn:aws:s3:::{c.documents_bucket}",
            f"arn:aws:s3:::{c.samples_bucket}",
        )
        uploads, work = f"{docs_arn}/{UPLOADS_PREFIX}*", f"{docs_arn}/{WORK_PREFIX}*"
        fingerprints = f"{samples_arn}/{FINGERPRINTS_PREFIX}*"

        def base(*, delete_uploads: bool = False) -> list[iam.PolicyStatement]:
            return [
                iam.PolicyStatement(
                    sid="ReadUploads", actions=["s3:GetObject"], resources=[uploads]
                ),
                *(
                    [
                        iam.PolicyStatement(
                            sid="DeleteOversize", actions=["s3:DeleteObject"], resources=[uploads]
                        )
                    ]
                    if delete_uploads
                    else []
                ),
                iam.PolicyStatement(
                    sid="ReadWriteWork", actions=["s3:GetObject", "s3:PutObject"], resources=[work]
                ),
                # Without ListBucket, S3 answers 403 (not 404) for a missing object
                iam.PolicyStatement(
                    sid="ListWork",
                    actions=["s3:ListBucket"],
                    resources=[docs_arn],
                    conditions={"StringLike": {"s3:prefix": [f"{WORK_PREFIX}*"]}},
                ),
                iam.PolicyStatement(
                    sid="Records",
                    actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"],
                    resources=[table.table_arn],
                ),
                iam.PolicyStatement(
                    sid="ReadConfig",  # catalog and notification settings
                    actions=["dynamodb:GetItem", "dynamodb:Query"],
                    resources=[config_table.table_arn],
                ),
                iam.PolicyStatement(
                    sid="Fingerprints",
                    actions=["s3:GetObject"],
                    resources=[fingerprints],
                ),
                iam.PolicyStatement(
                    sid="ListFingerprints",
                    actions=["s3:ListBucket"],
                    resources=[samples_arn],
                    conditions={"StringLike": {"s3:prefix": [f"{FINGERPRINTS_PREFIX}*"]}},
                ),
                iam.PolicyStatement(
                    sid="DataKey",
                    actions=["kms:Decrypt", "kms:GenerateDataKey"],
                    resources=[key.key_arn],
                ),
                # Textract has no resource-level permissions: limited to the stack's region
                iam.PolicyStatement(
                    sid="Ocr",
                    actions=["textract:DetectDocumentText"],
                    resources=["*"],
                    conditions={"StringEquals": {"aws:RequestedRegion": self.region}},
                ),
                iam.PolicyStatement(
                    sid="Events",
                    actions=["events:PutEvents"],
                    resources=[bus.event_bus_arn, default_bus],
                ),
            ]

        bedrock_arns = bedrock_model_resources(
            c.bedrock.validation_model, self.region, self.account
        )
        agent_statements = [
            iam.PolicyStatement(
                sid="BedrockInvoke",
                actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                resources=bedrock_arns,
            ),
        ]
        agent_env = {
            **env,
            "MODEL_ID": c.bedrock.validation_model,
            "MIN_TYPE_CONFIDENCE": str(c.processing.min_type_confidence),
        }
        if knowledge_base_id and knowledge_base_arn:
            agent_env["KNOWLEDGE_BASE_ID"] = knowledge_base_id
            agent_statements.append(
                iam.PolicyStatement(
                    sid="KnowledgeBase",
                    actions=["bedrock:Retrieve"],
                    resources=[knowledge_base_arn],
                )
            )

        self.fastgate_dlq = dlq(self, "FastGateDlq", c.resource_name("fastgate-dlq"))
        self.fastgate = python_function(
            self,
            "FastGate",
            name=c.resource_name("fastgate"),
            description="FastGate: detects documents without content (no AI)",
            code=code_dirs["fastgate"],
            handler="docval.handlers.fastgate_upload.handler",
            memory=2048,
            timeout=Duration.seconds(90),
            env={**env, "SCREEN_ON_UPLOAD": str(c.processing.screen_on_upload).lower()},
            dlq=self.fastgate_dlq,
            statements=base(delete_uploads=True),
            reserved_concurrency=c.processing.fastgate_reserved_concurrency,
            boundary=boundary,
        )
        self.validate = python_function(
            self,
            "ValidateDocument",
            name=c.resource_name("validate-document"),
            description="Validates the type and extracts information with the agent (Bedrock)",
            code=code_dirs["agent"],
            handler="docval.handlers.validate_document.handler",
            memory=1024,
            timeout=Duration.seconds(180),
            env=agent_env,
            statements=[*base(), *agent_statements],
            boundary=boundary,
        )
        self.screen_dlq = dlq(self, "ScreenDlq", c.resource_name("screen-dlq"))
        self.screen = python_function(
            self,
            "ScreenDocument",
            name=c.resource_name("screen-document"),
            description="AI screening at upload: immediate rejection if it is not a document",
            code=code_dirs["agent"],
            handler="docval.handlers.screen_document.handler",
            memory=1024,
            timeout=Duration.seconds(180),
            env=agent_env,
            dlq=self.screen_dlq,
            statements=[*base(), *agent_statements],
            boundary=boundary,
        )
        self.workflow = python_function(
            self,
            "Workflow",
            name=c.resource_name("workflow"),
            description="Request workflow steps (prepare, finalize)",
            code=code_dirs["api"],
            handler="docval.handlers.workflow.handler",
            timeout=Duration.seconds(60),
            env=env,
            statements=[
                iam.PolicyStatement(
                    sid="Records",
                    actions=[
                        "dynamodb:GetItem",
                        "dynamodb:PutItem",
                        "dynamodb:UpdateItem",
                        "dynamodb:Query",
                    ],
                    resources=[table.table_arn],
                ),
                iam.PolicyStatement(
                    sid="ReadConfig",
                    actions=["dynamodb:GetItem"],
                    resources=[config_table.table_arn],
                ),
                iam.PolicyStatement(
                    sid="DataKey",
                    actions=["kms:Decrypt", "kms:GenerateDataKey"],
                    resources=[key.key_arn],
                ),
                iam.PolicyStatement(
                    sid="Events", actions=["events:PutEvents"], resources=[bus.event_bus_arn]
                ),
            ],
            boundary=boundary,
        )
        reasons = {
            "*": "Textract and X-Ray do not support resource-level permissions.",
            uploads: "Uploaded PDFs under requests/: the request and document ids are dynamic.",
            work: "Intermediate results under work/ (dynamic keys).",
            fingerprints: "Fingerprints of every type (one file per type).",
        }
        for fn in (self.fastgate, self.validate, self.screen):
            acknowledge_wildcards(fn.role, reasons)  # type: ignore[arg-type]
        for fn in (self.validate, self.screen):
            acknowledge_wildcards(
                fn.role,  # type: ignore[arg-type]
                {
                    bedrock_arns[-1]: "The cross-region inference profile routes to the base model "
                    "in the region with capacity; limited to the model family."
                },
            )

        # --- triggers ------------------------------------------------------------------------
        events.Rule(
            self,
            "OnUpload",
            rule_name=c.resource_name("on-upload"),
            description="Every uploaded PDF triggers FastGate",
            event_pattern=events.EventPattern(
                source=["aws.s3"],
                detail_type=["Object Created"],
                detail={
                    "bucket": {"name": [documents.bucket_name]},
                    "object": {"key": [{"prefix": UPLOADS_PREFIX}]},
                },
            ),
            targets=[
                targets.LambdaFunction(
                    self.fastgate,
                    dead_letter_queue=self.fastgate_dlq,
                    retry_attempts=2,
                    max_event_age=Duration.hours(1),
                )
            ],
        )
        events.Rule(
            self,
            "OnScreen",
            rule_name=c.resource_name("on-screen"),
            description="A document that passed FastGate → immediate screening by the agent",
            event_pattern=events.EventPattern(
                source=[INTERNAL_SOURCE], detail_type=[SCREEN_REQUESTED]
            ),
            targets=[
                targets.LambdaFunction(
                    self.screen,
                    dead_letter_queue=self.screen_dlq,
                    retry_attempts=2,
                    max_event_age=Duration.hours(1),
                )
            ],
        )
        self.state_machine = self._workflow(c)
        if c.events.restrict_publishers:
            # Only the four processing roles (and publisher_role_arns) may publish on idp-events
            allowed = [
                fn.role.role_arn  # type: ignore[union-attr]
                for fn in (self.fastgate, self.validate, self.screen, self.workflow)
            ] + list(c.events.publisher_role_arns)
            events.CfnEventBusPolicy(
                self,
                "RestrictPublishers",
                statement_id="DenyPutEventsExceptProcessing",
                event_bus_name=bus.event_bus_name,
                statement={
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "events:PutEvents",
                    "Resource": bus.event_bus_arn,
                    "Condition": {"ArnNotEquals": {"aws:PrincipalArn": allowed}},
                },
            )
        for name, value in {
            "FastGateFunction": self.fastgate.function_name,
            "ValidateDocumentFunction": self.validate.function_name,
            "RequestWorkflowArn": self.state_machine.state_machine_arn,
        }.items():
            CfnOutput(self, name, value=value)

    def _step(self, cid: str, action: str, *, failed: bool = False) -> tasks.LambdaInvoke:
        payload = {"action": action, "requestId": sfn.JsonPath.string_at("$.requestId")}
        if failed:
            payload["failed"] = True
        t = tasks.LambdaInvoke(
            self,
            cid,
            lambda_function=self.workflow,
            payload=sfn.TaskInput.from_object(payload),
            payload_response_only=True,
        )
        t.add_retry(
            errors=["States.ALL"], interval=Duration.seconds(2), max_attempts=3, backoff_rate=2
        )
        return t

    def _workflow(self, c: EnvConfig) -> sfn.StateMachine:
        """Prepare → Map(ValidateDocument) → Finalize. Only ids travel through Step Functions."""
        validate_all = sfn.Map(
            self,
            "ValidateDocuments",
            items_path="$.documents",
            max_concurrency=c.processing.map_concurrency,
            result_path=sfn.JsonPath.DISCARD,
        )
        doc = tasks.LambdaInvoke(
            self, "ValidateEach", lambda_function=self.validate, payload_response_only=True
        )
        # Bedrock throttling or transient errors: retry with growing waits
        doc.add_retry(
            errors=["States.ALL"],
            interval=Duration.seconds(10),
            max_attempts=2,
            backoff_rate=3,
            jitter_strategy=sfn.JitterType.FULL,
        )
        # One failed document does not stop the request: Finalize sends it to review
        doc.add_catch(sfn.Pass(self, "DocumentFailed"), result_path="$.error")
        validate_all.item_processor(doc)
        run = sfn.Parallel(self, "Run", result_path=sfn.JsonPath.DISCARD).branch(
            self._step("Prepare", "prepare").next(validate_all)
        )
        run.add_catch(
            self._step("FinalizeAfterError", "finalize", failed=True), result_path="$.error"
        )
        definition = run.next(self._step("Finalize", "finalize"))
        log_group = logs.LogGroup(
            self,
            "RequestWorkflowLogs",
            log_group_name=f"/aws/vendedlogs/states/{c.resource_name('request')}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        machine = sfn.StateMachine(
            self,
            "RequestWorkflow",
            state_machine_name=c.resource_name("request"),
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            state_machine_type=sfn.StateMachineType.STANDARD,
            timeout=Duration.minutes(30),
            tracing_enabled=True,
            logs=sfn.LogOptions(
                destination=log_group, level=sfn.LogLevel.ALL, include_execution_data=False
            ),
        )
        reasons = {
            "*": "Step Functions log delivery and X-Ray do not support resource-level permissions."
        }
        for fn in (self.validate, self.workflow):
            logical = self.resolve(self.get_logical_id(fn.node.default_child))  # type: ignore[arg-type]
            reasons[f"<{logical}.Arn>:*"] = (
                "Step Functions invokes the function by ARN and versions."
            )
        acknowledge_wildcards(machine.role, reasons)
        return machine
