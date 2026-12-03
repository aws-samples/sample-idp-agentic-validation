# SPDX-License-Identifier: Apache-2.0
"""TrailStack (optional, `cloudtrail.create`): multi-region trail of management events with
log file validation, in a private bucket. Create it only if the account has no trail yet: a
second trail duplicates cost. The alerts do not need it (management events already reach the
default bus)."""

from __future__ import annotations

from aws_cdk import Acknowledgment, CfnOutput, Duration, RemovalPolicy, Stack, Validations
from aws_cdk import aws_cloudtrail as cloudtrail
from aws_cdk import aws_s3 as s3
from constructs import Construct

from docval_infra.config import EnvConfig


class TrailStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, config: EnvConfig, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        destroy = c.storage.removal == "destroy"
        self.bucket = s3.Bucket(
            self,
            "TrailBucket",
            bucket_name=c.resource_name(f"trail-{c.account}"),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            lifecycle_rules=[
                s3.LifecycleRule(expiration=Duration.days(c.cloudtrail.retention_days))
            ],
            removal_policy=RemovalPolicy.DESTROY if destroy else RemovalPolicy.RETAIN,
            auto_delete_objects=destroy,
        )
        Validations.of(self.bucket).acknowledge(
            Acknowledgment(
                id="AwsSolutions-S1",
                reason="It is the destination of the trail logs; access logging would be a loop.",
            )
        )
        self.trail = cloudtrail.Trail(
            self,
            "Trail",
            trail_name=c.resource_name("trail"),
            bucket=self.bucket,
            is_multi_region_trail=True,
            enable_file_validation=True,
            include_global_service_events=True,
            management_events=cloudtrail.ReadWriteType.ALL,
        )
        CfnOutput(self, "TrailBucketName", value=self.bucket.bucket_name)
