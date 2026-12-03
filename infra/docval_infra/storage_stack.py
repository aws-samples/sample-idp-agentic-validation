# SPDX-License-Identifier: Apache-2.0
"""StorageStack: KMS key, buckets (documents, samples, access logs), DynamoDB tables (requests,
config) and the write-only secret of the service IdP test client. Private and encrypted.

Documents and samples are only uploaded and read with presigned URLs signed by the Lambdas.
"""

from __future__ import annotations

from aws_cdk import Acknowledgment, CfnOutput, Duration, RemovalPolicy, Stack, Validations
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as sm
from constructs import Construct

from docval_infra.config import EnvConfig

UPLOADS_PREFIX = "requests/"  # requests/{requestId}/{documentId}.pdf
WORK_PREFIX = "work/"  # work/{requestId}/{documentId}/{fastgate,agent}.json
SAMPLES_PREFIX = "samples/"  # samples/{typeId}/{TEMPLATE|EXAMPLE}/{file}.pdf (+ .metadata.json)
FINGERPRINTS_PREFIX = "fingerprints/"  # fingerprints/{typeId}.json
UPLOAD_HEADERS = [
    "Content-Type",
    "x-amz-server-side-encryption",
    "x-amz-server-side-encryption-aws-kms-key-id",
]


class StorageStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        extra_origins: list[str] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        destroy = c.storage.removal == "destroy"
        removal = RemovalPolicy.DESTROY if destroy else RemovalPolicy.RETAIN
        origins = [*c.storage.cors_allowed_origins, *(extra_origins or [])]

        self.key = kms.Key(
            self,
            "DataKey",
            alias=f"alias/{c.prefix}-data",
            description=f"{c.prefix}: documents, samples, records and secrets",
            enable_key_rotation=True,
            removal_policy=removal,
        )
        # The audit log group (EventsStack) is encrypted with this key. The ARN is built from
        # the config (literal) so the stacks do not depend on each other.
        audit_log_group = f"/aws/events/{c.resource_name('idp-audit')}"
        audit_log_group_arn = f"arn:aws:logs:{c.region}:{c.account}:log-group:{audit_log_group}"
        self.key.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AuditLogGroup",
                principals=[iam.ServicePrincipal(f"logs.{c.region}.amazonaws.com")],
                actions=[
                    "kms:Encrypt",
                    "kms:Decrypt",
                    "kms:ReEncrypt*",
                    "kms:GenerateDataKey*",
                    "kms:Describe*",
                ],
                resources=["*"],
                conditions={"ArnLike": {"kms:EncryptionContext:aws:logs:arn": audit_log_group_arn}},
            )
        )
        self.access_logs = s3.Bucket(
            self,
            "AccessLogs",
            bucket_name=c.resource_name(f"access-logs-{c.account}"),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,  # access logs do not support SSE-KMS
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(90))],
            removal_policy=removal,
            auto_delete_objects=destroy,
        )
        cors = (
            [
                s3.CorsRule(
                    allowed_methods=[s3.HttpMethods.PUT, s3.HttpMethods.POST],
                    allowed_origins=origins,
                    allowed_headers=UPLOAD_HEADERS,  # headers signed in the presigned URL
                    exposed_headers=["ETag"],
                    max_age=3000,
                )
            ]
            if origins
            else []
        )
        self.documents = self._bucket(
            "Documents",
            c.documents_bucket,
            cors,
            removal,
            destroy,
            [
                s3.LifecycleRule(
                    id="expire-documents",
                    expiration=Duration.days(c.storage.retention_days),
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
                s3.LifecycleRule(
                    id="expire-work",
                    prefix=WORK_PREFIX,
                    expiration=Duration.days(c.storage.effective_work_retention_days),
                ),
            ],
        )
        # EventBridge so FastGate reacts to every upload (native CloudFormation property: the
        # CDK `event_bridge_enabled=True` adds a helper Lambda that is not needed)
        cfn_documents = self.documents.node.default_child
        if not isinstance(cfn_documents, s3.CfnBucket):  # pragma: no cover - CDK invariant
            raise TypeError("expected a CfnBucket")
        cfn_documents.notification_configuration = s3.CfnBucket.NotificationConfigurationProperty(
            event_bridge_configuration=s3.CfnBucket.EventBridgeConfigurationProperty(
                event_bridge_enabled=True
            )
        )
        # Samples (no expiration: they define the catalog). Versioned to undo a bad upload.
        self.samples = self._bucket(
            "Samples",
            c.samples_bucket,
            cors,
            removal,
            destroy,
            [
                s3.LifecycleRule(
                    id="old-versions",
                    noncurrent_version_expiration=Duration.days(30),
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                )
            ],
            versioned=True,
        )

        self.table = self._table("Requests", c.resource_name("requests"), removal, destroy, "ttl")
        self.config_table = self._table("Config", c.resource_name("config"), removal, destroy)

        # Test client of the service IdP (only for "Probar conexión"). Created with a placeholder;
        # the admin Lambda writes it and NEVER returns it.
        self.auth_secret = sm.Secret(
            self,
            "ServiceAuthClient",
            secret_name=c.auth_secret_name,
            description=f"{c.prefix}: service IdP test client (write-only from the portal)",
            encryption_key=self.key,
            generate_secret_string=sm.SecretStringGenerator(
                secret_string_template="{}",  # noqa: S106  # nosec B106
                generate_string_key="placeholder",
            ),
            removal_policy=removal,
        )
        Validations.of(self.auth_secret).acknowledge(
            Acknowledgment(
                id="AwsSolutions-SMG4",
                reason="Credentials of a client of an EXTERNAL IdP (Cognito pool or Auth0): they "
                "are rotated in that IdP and saved again from the portal.",
            )
        )
        for name, value in {
            "DocumentsBucket": self.documents.bucket_name,
            "SamplesBucket": self.samples.bucket_name,
            "RequestsTable": self.table.table_name,
            "ConfigTable": self.config_table.table_name,
            "DataKeyArn": self.key.key_arn,
        }.items():
            CfnOutput(self, name, value=value)
        Validations.of(self.access_logs).acknowledge(
            Acknowledgment(
                id="AwsSolutions-S1",
                reason="It is the access-logs destination; logging itself would be a loop.",
            )
        )

    def _bucket(self, cid, name, cors, removal, destroy, lifecycle, versioned=False) -> s3.Bucket:
        bucket = s3.Bucket(
            self,
            cid,
            bucket_name=name,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.KMS,
            encryption_key=self.key,
            bucket_key_enabled=True,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            server_access_logs_bucket=self.access_logs,
            server_access_logs_prefix=f"{cid.lower()}/",
            cors=cors,
            lifecycle_rules=lifecycle,
            versioned=versioned,
            removal_policy=removal,
            auto_delete_objects=destroy,
        )
        # Only objects encrypted with OUR key: any PUT declaring another key is denied
        bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyWrongEncryptionKey",
                effect=iam.Effect.DENY,
                principals=[iam.AnyPrincipal()],
                actions=["s3:PutObject"],
                resources=[bucket.arn_for_objects("*")],
                conditions={
                    "StringNotEqualsIfExists": {
                        "s3:x-amz-server-side-encryption-aws-kms-key-id": self.key.key_arn
                    }
                },
            )
        )
        return bucket

    def _table(self, cid, name, removal, destroy, ttl: str | None = None) -> ddb.TableV2:
        return ddb.TableV2(
            self,
            cid,
            table_name=name,
            partition_key=ddb.Attribute(name="pk", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="sk", type=ddb.AttributeType.STRING),
            billing=ddb.Billing.on_demand(),
            encryption=ddb.TableEncryptionV2.customer_managed_key(self.key),
            point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),
            time_to_live_attribute=ttl,
            deletion_protection=not destroy,
            removal_policy=removal,
        )
