# SPDX-License-Identifier: Apache-2.0
"""PipelineStack: CDK Pipelines (CodePipeline V2) with quality gates before and after deploying.

    Source → Synth (lint + audit + tests + portal tests + Lambdas + cdk synth with cdk-nag)
           → SelfMutate → Assets → Deploy[ EvalGate (pre) → stacks → VerifyAuth (post) ]

- Source: a zip in S3 (`make pipeline-push`, from `git archive`), CodeConnections or CodeCommit.
- The real environment config is NOT in the repo: it is read from s3://<ci>/config/<env>.yaml.
- EvalGate: FastGate on the generic negatives (offline OCR) and on the samples of the environment
  (TEMPLATE → EMPTY_FORM, EXAMPLE → pass; Textract OCR). Detection ≥ threshold, 0 false rejects.
- VerifyAuth: every route answers 401 without a token; with the test client of the portal, the
  configured IdP gets 200 on GET /document-types.
"""

from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
import jsii
from aws_cdk import (
    Acknowledgment,
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    Validations,
    pipelines,
)
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_codecommit as codecommit
from aws_cdk import aws_codepipeline as codepipeline
from aws_cdk import aws_codepipeline_actions as cpactions
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from constructs import Construct

from docval_infra.config import EnvConfig, PipelineSource
from docval_infra.storage_stack import SAMPLES_PREFIX

CDK_CLI_VERSION = "2.1148.0"  # same as the Makefile
UV_VERSION = "0.11.28"
NPM_REGISTRY = "https://registry.npmjs.org"
RUNTIMES = codebuild.BuildSpec.from_object(
    {"phases": {"install": {"runtime-versions": {"python": "3.12", "nodejs": "22"}}}}
)
# ARM, like the Lambdas: page rendering (pdfium, Pillow) gives the same results as in production
BUILD_ENV = codebuild.BuildEnvironment(
    build_image=codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
    compute_type=codebuild.ComputeType.LARGE,
)


class DeployStage(cdk.Stage):
    """The solution stacks inside the pipeline (same names as with `make deploy`)."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        code_dirs: dict[str, Path],
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        from docval_infra.app import add_stacks, govern

        self.stacks = add_stacks(self, config, code_dirs)
        govern(self, config, nag=False)  # cdk-nag already runs from the App over the whole tree


class PipelineStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        code_dirs: dict[str, Path],
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        destroy = c.storage.removal == "destroy"
        removal = RemovalPolicy.DESTROY if destroy else RemovalPolicy.RETAIN
        logs_bucket = s3.Bucket(
            self,
            "CiLogs",
            bucket_name=c.resource_name(f"ci-logs-{c.account}"),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(90))],
            removal_policy=removal,
            auto_delete_objects=destroy,
        )
        # Optional customer managed key for the CI bucket (default: S3-managed keys)
        self.ci_key = (
            kms.Key(
                self,
                "CiKey",
                alias=f"alias/{c.resource_name('ci')}",
                description=f"{c.prefix}: CI artifact bucket",
                enable_key_rotation=True,
                removal_policy=removal,
            )
            if c.pipeline.ci_bucket_kms
            else None
        )
        # source/ (zip), config/ (environment yaml), reports/
        self.ci_bucket = s3.Bucket(
            self,
            "Ci",
            bucket_name=c.resource_name(f"ci-{c.account}"),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.KMS if self.ci_key else s3.BucketEncryption.S3_MANAGED,
            encryption_key=self.ci_key,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            versioned=True,  # the S3 source needs versioning
            server_access_logs_bucket=logs_bucket,
            server_access_logs_prefix="ci/",
            lifecycle_rules=[
                s3.LifecycleRule(id="reports", prefix="reports/", expiration=Duration.days(180)),
                s3.LifecycleRule(
                    id="old-versions", noncurrent_version_expiration=Duration.days(30)
                ),
            ],
            removal_policy=removal,
            auto_delete_objects=destroy,
        )
        bucket, env_name = self.ci_bucket, c.env_name
        source = self._source(c)
        prepare = [
            f"aws s3 cp s3://{bucket.bucket_name}/config/{env_name}.yaml "
            f"infra/config/{env_name}.yaml --only-show-errors",
            "uv sync --all-packages --frozen",
            f"uv run --all-packages --frozen python scripts/ci_prepare_config.py {env_name}",
        ]
        install = [f"pip install --quiet uv=={UV_VERSION}"]
        read_config = iam.PolicyStatement(
            actions=["s3:GetObject"], resources=[bucket.arn_for_objects(f"config/{env_name}.yaml")]
        )
        # Steps that read config/ or write reports/ also need the bucket key when it is a CMK
        ci_key_use = (
            [
                iam.PolicyStatement(
                    actions=["kms:Decrypt", "kms:GenerateDataKey"],
                    resources=[self.ci_key.key_arn],
                )
            ]
            if self.ci_key
            else []
        )
        run = "uv run --all-packages --frozen"
        synth = pipelines.CodeBuildStep(
            "Synth",
            input=source,
            install_commands=install,
            commands=[
                *prepare,
                f"{run} ruff check .",
                f"{run} ruff format --check .",
                f"{run} python scripts/audit_deps.py",
                f"{run} python -m eval.generator --split all --out eval/dataset",
                f'{run} pytest -m "not aws" -q',
                "cd portal && npm ci --no-audit --no-fund && npm run lint && npm test && cd ..",
                # T024: production dependencies of the portal (the registry is the public one)
                "cd portal && npm audit --omit=dev --audit-level=high && cd ..",
                f"{run} python scripts/build_lambdas.py",
                f"cd infra && npx --yes aws-cdk@{CDK_CLI_VERSION} synth -c env={env_name} --quiet",
            ],
            primary_output_directory="infra/cdk.out",
            env={
                "JSII_SILENCE_WARNING_DEPRECATED_NODE_VERSION": "1",
                "npm_config_registry": NPM_REGISTRY,
            },
            role_policy_statements=[read_config, *ci_key_use],
            timeout=Duration.minutes(40),
        )
        pipeline = pipelines.CodePipeline(
            self,
            "Pipeline",
            pipeline_name=c.resource_name("pipeline"),
            pipeline_type=codepipeline.PipelineType.V2,
            synth=synth,
            cli_version=CDK_CLI_VERSION,
            cross_account_keys=True,  # artifacts encrypted with an own KMS key (with rotation)
            enable_key_rotation=True,
            docker_enabled_for_synth=False,
            publish_assets_in_parallel=False,
            code_build_defaults=pipelines.CodeBuildOptions(
                build_environment=BUILD_ENV, partial_build_spec=RUNTIMES
            ),
        )
        samples_arn = f"arn:aws:s3:::{c.samples_bucket}"
        key_alias = f"arn:aws:kms:{self.region}:{self.account}:key/*"
        gate = pipelines.CodeBuildStep(
            "EvalGate",
            input=source,
            install_commands=install,
            commands=[*prepare, f"{run} python scripts/ci_eval_gate.py {env_name}"],
            env={"CI_BUCKET": bucket.bucket_name},
            role_policy_statements=[
                read_config,
                *ci_key_use,
                iam.PolicyStatement(
                    actions=["s3:PutObject"],
                    resources=[bucket.arn_for_objects(f"reports/{env_name}/*")],
                ),
                # The samples of the environment (none on the first deploy: the bucket is new)
                iam.PolicyStatement(
                    actions=["s3:ListBucket"],
                    resources=[samples_arn],
                    conditions={"StringLike": {"s3:prefix": [f"{SAMPLES_PREFIX}*"]}},
                ),
                iam.PolicyStatement(
                    actions=["s3:GetObject"], resources=[f"{samples_arn}/{SAMPLES_PREFIX}*"]
                ),
                iam.PolicyStatement(
                    actions=["kms:Decrypt"],
                    resources=[key_alias],
                    conditions={
                        "StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}
                    },
                ),
                iam.PolicyStatement(
                    actions=["textract:DetectDocumentText"],
                    resources=["*"],
                    conditions={"StringEquals": {"aws:RequestedRegion": self.region}},
                ),
            ],
            timeout=Duration.minutes(60),
        )
        verify = pipelines.CodeBuildStep(
            "VerifyAuth",
            input=source,
            install_commands=install,
            commands=[*prepare, f"{run} python scripts/smoke_api.py {env_name}"],
            role_policy_statements=[
                read_config,
                *ci_key_use,
                iam.PolicyStatement(
                    actions=["cloudformation:DescribeStacks"],
                    resources=[
                        f"arn:aws:cloudformation:{self.region}:{self.account}:stack/{c.resource_name('api')}/*"
                    ],
                ),
                iam.PolicyStatement(
                    actions=["ssm:GetParameter"],
                    resources=[
                        f"arn:aws:ssm:{self.region}:{self.account}:parameter{c.auth_parameter}"
                    ],
                ),
                iam.PolicyStatement(
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[
                        f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:{c.auth_secret_name}-*"
                    ],
                ),
                iam.PolicyStatement(
                    actions=["kms:Decrypt"],
                    resources=[key_alias],
                    conditions={
                        "StringEquals": {
                            "kms:ViaService": f"secretsmanager.{self.region}.amazonaws.com"
                        }
                    },
                ),
            ],
            timeout=Duration.minutes(15),
        )
        stage = DeployStage(
            self,
            "Deploy",
            config=c,
            code_dirs=code_dirs,
            env=cdk.Environment(account=c.account, region=c.region),
        )
        self.stage_stacks = stage.stacks
        pipeline.add_stage(stage, pre=[gate], post=[verify])
        pipeline.build_pipeline()
        CfnOutput(self, "CiBucket", value=bucket.bucket_name)
        CfnOutput(self, "PipelineName", value=c.resource_name("pipeline"))
        Validations.of(logs_bucket).acknowledge(
            Acknowledgment(id="AwsSolutions-S1", reason="It is the access-logs destination bucket.")
        )
        for rule, reason in {
            "AwsSolutions-S1": "CodePipeline artifacts (temporary, KMS): the execution history "
            "gives the traceability.",
            "AwsSolutions-CB3": "No privileged mode (no Docker); inherited from CDK Pipelines.",
        }.items():
            Validations.of(pipeline).acknowledge(Acknowledgment(id=rule, reason=reason))
        cdk.Aspects.of(self).add(_PipelineWildcards())

    def _source(self, c: EnvConfig) -> pipelines.CodePipelineSource:
        p = c.pipeline
        if p.source is PipelineSource.CODECONNECTIONS:
            return pipelines.CodePipelineSource.connection(
                p.repository,
                p.branch,  # type: ignore[arg-type]
                connection_arn=p.connection_arn,
            )  # type: ignore[arg-type]
        if p.source is PipelineSource.CODECOMMIT:
            repo = codecommit.Repository.from_repository_name(self, "Repo", p.repository)  # type: ignore[arg-type]
            return pipelines.CodePipelineSource.code_commit(repo, p.branch)
        # No automatic trigger: `make pipeline-push` uploads the zip and starts the execution
        return pipelines.CodePipelineSource.s3(
            self.ci_bucket, p.s3_object_key, trigger=cpactions.S3Trigger.NONE
        )


def _nag_format(value) -> str:
    """How cdk-nag prints a resource or action in the granular IAM5 id."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if "Ref" in value:
            return f"<{value['Ref']}>"
        if "Fn::GetAtt" in value:
            return f"<{'.'.join(value['Fn::GetAtt'])}>"
        if "Fn::Join" in value:
            sep, parts = value["Fn::Join"]
            return sep.join(_nag_format(p) for p in parts)
    return str(value)


@jsii.implements(cdk.IAspect)
class _PipelineWildcards:
    """Acknowledges, one by one, the wildcard actions and resources of the pipeline stack's
    policies. CDK Pipelines generates them (CodeBuild logs and report groups, artifacts bucket,
    its KMS key, assume of the cdk-* bootstrap roles); the gate ones were reviewed: Textract has
    no resources, the samples prefix and the KMS key via S3/Secrets Manager only."""

    REASON = (
        "Wildcard generated by CDK Pipelines or needed by the gate (Textract, the samples prefix, "
        "KMS only via S3 or Secrets Manager). Reviewed."
    )

    def visit(self, node) -> None:
        if not isinstance(node, iam.CfnPolicy):
            return
        doc = Stack.of(node).resolve(node.policy_document)
        ids: set[str] = set()
        for st in doc.get("Statement", []):
            for key in ("Action", "Resource"):
                values = st.get(key, [])
                for v in values if isinstance(values, list) else [values]:
                    text = _nag_format(v)
                    if "*" in text:
                        ids.add(f"AwsSolutions::AwsSolutions-IAM5[{key}::{text}]")
        for finding in sorted(ids):
            Validations.of(node).acknowledge(Acknowledgment(id=finding, reason=self.REASON))
