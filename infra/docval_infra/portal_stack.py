# SPDX-License-Identifier: Apache-2.0
"""PortalStack: hosting of the admin portal (portal/): private S3 read only by CloudFront (OAC).

The bundle is static code without data: data sits behind the API, which requires the Cognito
token of an admin. That is why the site is reachable and the bucket is not. The runtime config
(`/config.json`: API URL and Cognito ids) is uploaded by `make portal` from the stack outputs.
"""

from __future__ import annotations

from aws_cdk import Acknowledgment, CfnOutput, Duration, RemovalPolicy, Stack, Validations
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from constructs import Construct

from docval_infra.config import EnvConfig


def content_security_policy(c: EnvConfig) -> str:
    r = c.region
    connect = [
        "'self'",
        # the API: its id is only known after the first deploy, so the wildcard is the default
        f"https://{c.portal.api_host or f'*.execute-api.{r}.amazonaws.com'}",
        f"https://{c.documents_bucket}.s3.{r}.amazonaws.com",  # presigned uploads
        f"https://{c.samples_bucket}.s3.{r}.amazonaws.com",
        f"https://cognito-idp.{r}.amazonaws.com",  # OIDC discovery
        f"https://{c.cognito_domain}",  # token and logout of the Hosted UI
    ]
    return "; ".join(
        [
            "default-src 'self'",
            "script-src 'self'",
            "style-src 'self' 'unsafe-inline'",
            # the uploaded logo is served from 'self' (/branding/*); https: keeps legacy logos
            "img-src 'self' data: blob: https:",
            "font-src 'self'",
            f"connect-src {' '.join(connect)}",
            f"form-action 'self' https://{c.cognito_domain}",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "object-src 'none'",
        ]
    )


class PortalStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, config: EnvConfig, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        destroy = c.storage.removal == "destroy"
        removal = RemovalPolicy.DESTROY if destroy else RemovalPolicy.RETAIN
        logs_bucket = s3.Bucket(
            self,
            "PortalLogs",
            bucket_name=c.resource_name(f"portal-logs-{c.account}"),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            # CloudFront standard logs are written with ACLs (ObjectWriter/Preferred required)
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_PREFERRED,
            lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(90))],
            removal_policy=removal,
            auto_delete_objects=destroy,
        )
        self.bucket = s3.Bucket(
            self,
            "PortalSite",
            bucket_name=c.portal_bucket,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            versioned=True,  # T025: a bad deploy or a stray write can be rolled back
            lifecycle_rules=[
                s3.LifecycleRule(id="old-versions", noncurrent_version_expiration=Duration.days(30))
            ],
            server_access_logs_bucket=logs_bucket,
            server_access_logs_prefix="site/",
            removal_policy=removal,
            auto_delete_objects=destroy,
        )
        if c.portal.writer_role_arns:
            # Only the deployer roles write the bundle; the admin Lambda keeps branding/* (logo)
            self.bucket.add_to_resource_policy(
                iam.PolicyStatement(
                    sid="DenyWritesOutsideAllowlist",
                    effect=iam.Effect.DENY,
                    principals=[iam.AnyPrincipal()],
                    actions=["s3:PutObject", "s3:DeleteObject"],
                    not_resources=[self.bucket.arn_for_objects("branding/*")],
                    conditions={"ArnNotLike": {"aws:PrincipalArn": c.portal.writer_role_arns}},
                )
            )
        headers = cloudfront.ResponseHeadersPolicy(
            self,
            "SecurityHeaders",
            response_headers_policy_name=c.resource_name("portal-security"),
            security_headers_behavior=cloudfront.ResponseSecurityHeadersBehavior(
                content_security_policy=cloudfront.ResponseHeadersContentSecurityPolicy(
                    content_security_policy=content_security_policy(c), override=True
                ),
                strict_transport_security=cloudfront.ResponseHeadersStrictTransportSecurity(
                    access_control_max_age=Duration.days(365),
                    include_subdomains=True,
                    override=True,
                ),
                content_type_options=cloudfront.ResponseHeadersContentTypeOptions(override=True),
                frame_options=cloudfront.ResponseHeadersFrameOptions(
                    frame_option=cloudfront.HeadersFrameOption.DENY, override=True
                ),
                referrer_policy=cloudfront.ResponseHeadersReferrerPolicy(
                    referrer_policy=cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN,
                    override=True,
                ),
            ),
        )
        self.distribution = cloudfront.Distribution(
            self,
            "Portal",
            comment=f"{c.prefix}: admin portal",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(self.bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                response_headers_policy=headers,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
            ),
            # SPA: unknown paths → index.html (with OAC, S3 answers 403 for missing objects)
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=code,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.seconds(0),
                )
                for code in (403, 404)
            ],
            enable_logging=True,
            log_bucket=logs_bucket,
            log_file_prefix="cloudfront/",
            price_class=cloudfront.PriceClass.PRICE_CLASS_100,
            http_version=cloudfront.HttpVersion.HTTP2_AND_3,
            minimum_protocol_version=cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
        )
        self.origin = f"https://{self.distribution.distribution_domain_name}"
        CfnOutput(self, "PortalUrl", value=f"{self.origin}/")
        CfnOutput(self, "PortalBucket", value=self.bucket.bucket_name)
        CfnOutput(self, "DistributionId", value=self.distribution.distribution_id)
        Validations.of(logs_bucket).acknowledge(
            Acknowledgment(id="AwsSolutions-S1", reason="It is the logs destination bucket.")
        )
        for rule, reason in {
            "AwsSolutions-CFR1": "No geo restriction: the data access is controlled by the API.",
            "AwsSolutions-CFR2": "No WAF on static content without data (the API has its WAF).",
            "AwsSolutions-CFR4": "Default *.cloudfront.net certificate; with a custom domain set "
            "TLS 1.2.",
        }.items():
            Validations.of(self.distribution).acknowledge(Acknowledgment(id=rule, reason=reason))
