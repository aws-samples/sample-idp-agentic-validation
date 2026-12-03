# SPDX-License-Identifier: Apache-2.0
"""ApiStack: REST API (regional) with WAF and TWO authorizers. No route without an authorizer.

- Service routes (`/document-types`, `/requests/...`): OIDC Lambda authorizer (TOKEN). It reads
  the provider chosen in the portal (SSM) at runtime and is fail-closed (401 without config).
- Admin routes (`/admin/...`): Cognito user pool of this stack (ID token). The admin Lambda also
  checks the `admins` group (403 otherwise).
Only the OPTIONS preflight (MOCK integration, no data) has no authorizer.
"""

from __future__ import annotations

import json
from pathlib import Path

from aws_cdk import Acknowledgment, CfnOutput, Duration, RemovalPolicy, Stack, Validations
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as sm
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_wafv2 as wafv2
from constructs import Construct

from docval.api.admin import AUTH_ROUTES as ADMIN_AUTH_ROUTES
from docval.api.admin import ROUTES as ADMIN_ROUTES
from docval.api.service import ROUTES as SERVICE_ROUTES
from docval_infra.config import EnvConfig
from docval_infra.lambdas import acknowledge_wildcards, permission_boundary, python_function
from docval_infra.storage_stack import FINGERPRINTS_PREFIX, SAMPLES_PREFIX, UPLOADS_PREFIX

BRANDING_PREFIX = "branding/"  # logo staging (samples bucket) and published logos (portal bucket)

STAGE = "v1"
CORS_HEADERS = "'Authorization,Content-Type'"
CORS_METHODS = "'GET,PUT,POST,DELETE,OPTIONS'"
ACCESS_LOG_FORMAT = {
    "requestId": "$context.requestId",
    "ip": "$context.identity.sourceIp",
    "method": "$context.httpMethod",
    "resource": "$context.resourcePath",
    "status": "$context.status",
    "latencyMs": "$context.responseLatency",
    "authorizerError": "$context.authorizer.error",
    "principal": "$context.authorizer.principalId",  # service routes (OIDC authorizer)
    "adminSub": "$context.authorizer.claims.sub",  # admin routes (Cognito authorizer)
    "wafStatus": "$context.waf.status",
}


def split_routes(routes) -> dict[str, list[str]]:
    """{"GET /a/{x}": fn} → {"/a/{x}": ["GET"]}"""
    out: dict[str, list[str]] = {}
    for route in routes:
        method, path = route.split(" ", 1)
        out.setdefault(path, []).append(method)
    return out


class ApiStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        table: ddb.ITableV2,
        config_table: ddb.ITableV2,
        documents: s3.IBucket,
        samples: s3.IBucket,
        key: kms.IKey,
        bus: events.IEventBus,
        auth_secret: sm.ISecret,
        state_machine: sfn.IStateMachine,
        code_dirs: dict[str, Path],
        portal_origin: str | None = None,
        knowledge_base_id: str | None = None,
        knowledge_base_arn: str | None = None,
        data_source_id: str | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        destroy = c.storage.removal == "destroy"
        self.portal_origin = portal_origin
        origins = [*c.storage.cors_allowed_origins, *([portal_origin] if portal_origin else [])]
        docs_arn, samples_arn = (
            f"arn:aws:s3:::{c.documents_bucket}",
            f"arn:aws:s3:::{c.samples_bucket}",
        )
        uploads = f"{docs_arn}/{UPLOADS_PREFIX}*"
        param_arn = f"arn:aws:ssm:{self.region}:{self.account}:parameter{c.auth_parameter}"

        boundary = permission_boundary(self, c, "api") if c.iam.permission_boundary else None
        env = {
            "TABLE_NAME": table.table_name,
            "CONFIG_TABLE_NAME": config_table.table_name,
            "BUCKET_NAME": documents.bucket_name,
            "SAMPLES_BUCKET_NAME": samples.bucket_name,
            "KMS_KEY_ARN": key.key_arn,
            "RECORD_TTL_DAYS": str(c.storage.record_ttl_days),
            "STATE_MACHINE_ARN": state_machine.state_machine_arn,
            "EVENT_BUS_NAME": bus.event_bus_name,
            "MAX_UPLOAD_BYTES": str(c.storage.max_upload_bytes),
            "DEFAULT_SECONDS_PER_DOCUMENT": str(c.processing.default_seconds_per_document),
            "MAX_DOCUMENTS_PER_CLIENT_PER_DAY": str(
                c.processing.max_documents_per_client_per_day or 0
            ),
            "CORS_ALLOWED_ORIGINS": json.dumps(origins),
            "DOCVAL_LANGUAGE": c.language,
            "LOG_LEVEL": "INFO",
        }
        service_statements = [
            iam.PolicyStatement(
                sid="Records",
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                    "dynamodb:ConditionCheckItem",
                ],
                resources=[table.table_arn],
            ),
            iam.PolicyStatement(
                sid="ReadCatalog",
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[config_table.table_arn],
            ),
            # Signs the presigned URLs and POST policies: both run with this s3:PutObject permission
            iam.PolicyStatement(
                sid="PresignUploads", actions=["s3:PutObject"], resources=[uploads]
            ),
            iam.PolicyStatement(
                sid="DataKey",
                actions=["kms:Decrypt", "kms:GenerateDataKey"],
                resources=[key.key_arn],
            ),
            iam.PolicyStatement(
                sid="StartWorkflow",
                actions=["states:StartExecution"],
                resources=[state_machine.state_machine_arn],
            ),
        ]
        self.service_fn = python_function(
            self,
            "ServiceApi",
            name=c.resource_name("api"),
            description="Service API (external systems): requests and documents",
            code=code_dirs["api"],
            handler="docval.api.service.handler",
            env=env,
            statements=service_statements,
            boundary=boundary,
        )
        admin_statements = [
            *service_statements,
            iam.PolicyStatement(
                sid="WriteConfig",
                actions=["dynamodb:PutItem", "dynamodb:DeleteItem"],
                resources=[config_table.table_arn],
            ),
            iam.PolicyStatement(
                sid="Samples",
                actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                resources=[
                    f"{samples_arn}/{SAMPLES_PREFIX}*",
                    f"{samples_arn}/{FINGERPRINTS_PREFIX}*",
                    f"{samples_arn}/{BRANDING_PREFIX}*",
                ],
            ),
            # T020: the type delete refuses while a document of the type is PROCESSING
            iam.PolicyStatement(
                sid="ScanActiveDocuments",
                actions=["dynamodb:Scan"],
                resources=[table.table_arn],
            ),
            iam.PolicyStatement(
                sid="ListSamples",
                actions=["s3:ListBucket"],
                resources=[samples_arn],
                conditions={
                    "StringLike": {"s3:prefix": [f"{SAMPLES_PREFIX}*", f"{FINGERPRINTS_PREFIX}*"]}
                },
            ),
            # Fingerprints of scanned templates (Textract has no resource-level permissions)
            iam.PolicyStatement(
                sid="Ocr",
                actions=["textract:DetectDocumentText"],
                resources=["*"],
                conditions={"StringEquals": {"aws:RequestedRegion": self.region}},
            ),
        ]
        auth_allowlist = {
            "AUTH_ALLOWED_ISSUERS": json.dumps(c.auth.allowed_issuers),
            "AUTH_ALLOWED_TOKEN_HOSTS": json.dumps(c.auth.allowed_token_hosts),
        }
        admin_env = {
            **env,
            "ADMIN_GROUP": c.admin.group,
            "FASTGATE_SETTINGS": c.fastgate_runtime.model_dump_json(),
        }
        branding_arn = f"arn:aws:s3:::{c.portal_bucket}/{BRANDING_PREFIX}*"
        if c.portal.enabled:  # T021: published logos; without the portal the logo routes answer 409
            admin_env["PORTAL_BUCKET_NAME"] = c.portal_bucket
            admin_statements.append(
                iam.PolicyStatement(
                    sid="PortalBranding",
                    actions=["s3:PutObject", "s3:DeleteObject"],
                    resources=[branding_arn],
                )
            )
        if knowledge_base_id and knowledge_base_arn and data_source_id:
            admin_env |= {"KNOWLEDGE_BASE_ID": knowledge_base_id, "DATA_SOURCE_ID": data_source_id}
            admin_statements.append(
                iam.PolicyStatement(
                    sid="KnowledgeBaseSync",
                    actions=[
                        "bedrock:StartIngestionJob",
                        "bedrock:ListIngestionJobs",
                        "bedrock:GetIngestionJob",
                    ],
                    resources=[knowledge_base_arn],
                )
            )
        self.admin_fn = python_function(
            self,
            "AdminApi",
            name=c.resource_name("admin"),
            description="Admin API (portal): catalog, samples, IdP, notifications, branding",
            code=code_dirs["fastgate"],  # needs FastGate to build the template fingerprints
            handler="docval.api.admin.handler",
            memory=2048,
            timeout=Duration.seconds(60),
            env=admin_env,
            statements=admin_statements,
            log_retention=logs.RetentionDays.ONE_YEAR,  # audit of configuration changes
            boundary=boundary,
        )
        # IdP settings: the only Lambda that reads/writes the auth SSM parameter and the secret
        self.admin_auth_fn = python_function(
            self,
            "AdminAuthApi",
            name=c.resource_name("admin-auth"),
            description="Admin API (portal): service IdP settings and test",
            code=code_dirs["auth"],
            handler="docval.api.admin.auth_handler",
            memory=256,
            timeout=Duration.seconds(30),
            env={
                "CONFIG_TABLE_NAME": config_table.table_name,
                "KMS_KEY_ARN": key.key_arn,
                "ADMIN_GROUP": c.admin.group,
                **auth_allowlist,
                "AUTH_CONFIG_PARAMETER": c.auth_parameter,
                "AUTH_SECRET_ID": auth_secret.secret_arn,
                "CORS_ALLOWED_ORIGINS": env["CORS_ALLOWED_ORIGINS"],
                "DOCVAL_LANGUAGE": c.language,
                "LOG_LEVEL": "INFO",
            },
            statements=[
                iam.PolicyStatement(
                    sid="ServiceAuthConfig",
                    actions=["ssm:GetParameter", "ssm:PutParameter"],
                    resources=[param_arn],
                ),
                iam.PolicyStatement(
                    sid="ServiceAuthSecret",
                    actions=["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue"],
                    resources=[auth_secret.secret_arn],
                ),
                # Binding of the secret to the token host
                iam.PolicyStatement(
                    sid="ReadWriteConfig",
                    actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem"],
                    resources=[config_table.table_arn],
                ),
                iam.PolicyStatement(
                    sid="DataKey",
                    actions=["kms:Decrypt", "kms:GenerateDataKey"],
                    resources=[key.key_arn],
                ),
            ],
            log_retention=logs.RetentionDays.ONE_YEAR,  # audit of IdP changes
            boundary=boundary,
        )
        self.authorizer_fn = python_function(
            self,
            "ServiceAuthorizer",
            name=c.resource_name("authorizer"),
            description="OIDC authorizer of the service routes (provider chosen in the portal)",
            code=code_dirs["auth"],
            handler="docval.auth.authorizer.handler",
            memory=256,
            timeout=Duration.seconds(10),
            reserved_concurrency=c.api.authorizer_reserved_concurrency,
            boundary=boundary,
            env={
                "AUTH_CONFIG_PARAMETER": c.auth_parameter,
                "AUTH_ALLOWED_ISSUERS": auth_allowlist["AUTH_ALLOWED_ISSUERS"],
                "LOG_LEVEL": "INFO",
            },
            statements=[
                iam.PolicyStatement(
                    sid="ReadServiceAuthConfig", actions=["ssm:GetParameter"], resources=[param_arn]
                )
            ],
        )
        acknowledge_wildcards(
            self.service_fn.role,  # type: ignore[arg-type]
            {uploads: "Presigned URLs are per document (requests/{requestId}/{documentId}.pdf)."},
        )
        acknowledge_wildcards(
            self.admin_fn.role,  # type: ignore[arg-type]
            {
                uploads: "Presigned URLs of the 'Probar validación' screen (per document).",
                f"{samples_arn}/{SAMPLES_PREFIX}*": "Samples of every type.",
                f"{samples_arn}/{FINGERPRINTS_PREFIX}*": "Fingerprints of every type.",
                f"{samples_arn}/{BRANDING_PREFIX}*": "Logo staging object (one fixed key).",
                **(
                    {branding_arn: "Published logos of the portal (branding/logo-<hash>)."}
                    if c.portal.enabled
                    else {}
                ),
            },
        )
        if c.auth.restrict_secret_access:
            self._restrict_secret(c, auth_secret)

        self._admin_pool(c, destroy)
        self._rest_api(c, origins)
        if c.waf.enabled:
            self._waf(c)
        self.url = self.api.url.rstrip("/")
        CfnOutput(self, "ApiUrl", value=self.url)
        CfnOutput(self, "UserPoolId", value=self.user_pool.user_pool_id)
        CfnOutput(self, "UserPoolClientId", value=self.portal_client.user_pool_client_id)
        CfnOutput(self, "CognitoDomain", value=c.cognito_domain)
        CfnOutput(self, "AuthConfigParameter", value=c.auth_parameter)

    # --- T018: resource policy of the IdP secret (optional) ---------------------------------------
    def _restrict_secret(self, c: EnvConfig, secret: sm.ISecret) -> None:
        """Explicit Deny on read/write of the secret value for every role not in the allowlist."""
        allowed = [self.admin_auth_fn.role.role_arn, *c.auth.secret_allowed_role_arns]  # type: ignore[union-attr]
        sm.CfnResourcePolicy(
            self,
            "AuthSecretPolicy",
            secret_id=secret.secret_arn,
            resource_policy=iam.PolicyDocument(
                statements=[
                    iam.PolicyStatement(
                        sid="DenyOutsideAllowlist",
                        effect=iam.Effect.DENY,
                        principals=[iam.AnyPrincipal()],
                        actions=["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue"],
                        resources=["*"],
                        conditions={"ArnNotLike": {"aws:PrincipalArn": allowed}},
                    )
                ]
            ).to_json(),
        )

    # --- Cognito (admins of the portal) -----------------------------------------------------------
    def _admin_pool(self, c: EnvConfig, destroy: bool) -> None:
        self.user_pool = cognito.UserPool(
            self,
            "Admins",
            user_pool_name=c.resource_name("admins"),
            self_sign_up_enabled=False,  # admins are created by an administrator
            sign_in_aliases=cognito.SignInAliases(email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            password_policy=cognito.PasswordPolicy(
                min_length=12,
                require_lowercase=True,
                require_uppercase=True,
                require_digits=True,
                require_symbols=True,
                temp_password_validity=Duration.days(3),
            ),
            mfa=cognito.Mfa.REQUIRED if c.admin.mfa == "required" else cognito.Mfa.OPTIONAL,
            mfa_second_factor=cognito.MfaSecondFactor(otp=True, sms=False),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            feature_plan=cognito.FeaturePlan.ESSENTIALS,
            deletion_protection=not destroy,
            removal_policy=RemovalPolicy.DESTROY if destroy else RemovalPolicy.RETAIN,
        )
        callbacks = [
            f"{o}/"
            for o in [*c.local_dev_origins, *([self.portal_origin] if self.portal_origin else [])]
        ]
        self.user_pool.add_domain(
            "HostedUi",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=c.cognito_domain_prefix),
            managed_login_version=cognito.ManagedLoginVersion.CLASSIC_HOSTED_UI,
        )
        self.portal_client = self.user_pool.add_client(
            "PortalClient",
            user_pool_client_name=c.resource_name("portal"),
            generate_secret=False,  # public client (SPA, Authorization Code + PKCE)
            auth_flows=cognito.AuthFlow(user_srp=True),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL],
                callback_urls=callbacks or ["https://localhost/"],
                logout_urls=callbacks or ["https://localhost/"],
            ),
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
            prevent_user_existence_errors=True,
            access_token_validity=Duration.hours(1),
            id_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.hours(12),
            enable_token_revocation=True,
        )
        cognito.CfnUserPoolGroup(
            self,
            "AdminsGroup",
            user_pool_id=self.user_pool.user_pool_id,
            group_name=c.admin.group,
            description="Administrators of the platform (admin portal)",
        )
        if c.admin.mfa != "required":
            Validations.of(self.user_pool).acknowledge(
                Acknowledgment(
                    id="AwsSolutions-COG2",
                    reason="MFA (TOTP) is optional by config "
                    "(admin.mfa); set it to required for production.",
                ),
            )
        Validations.of(self.user_pool).acknowledge(
            Acknowledgment(
                id="AwsSolutions-COG8",
                reason="Threat protection needs the Cognito Plus "
                "plan (per active user cost); enable it if the deployer requires it.",
            ),
        )

    # --- REST API --------------------------------------------------------------------------------
    def _rest_api(self, c: EnvConfig, origins: list[str]) -> None:
        access_logs = logs.LogGroup(
            self,
            "ApiAccessLogs",
            log_group_name=f"/aws/apigateway/{c.resource_name('api')}",
            retention=logs.RetentionDays.ONE_YEAR,
            removal_policy=RemovalPolicy.DESTROY,
        )
        self.api = apigw.RestApi(
            self,
            "Api",
            rest_api_name=c.resource_name("api"),
            description="doc-validator API (service + admin)",
            endpoint_types=[apigw.EndpointType.REGIONAL],
            cloud_watch_role=True,
            cloud_watch_role_removal_policy=RemovalPolicy.DESTROY,
            deploy_options=apigw.StageOptions(
                stage_name=STAGE,
                throttling_rate_limit=c.api.throttle_rate,
                throttling_burst_limit=c.api.throttle_burst,
                logging_level=apigw.MethodLoggingLevel.ERROR,
                tracing_enabled=True,
                access_log_destination=apigw.LogGroupLogDestination(access_logs),
                access_log_format=apigw.AccessLogFormat.custom(json.dumps(ACCESS_LOG_FORMAT)),
            ),
        )
        validator = self.api.add_request_validator(
            "Validator", validate_request_parameters=True, validate_request_body=True
        )
        service_auth = apigw.TokenAuthorizer(
            self,
            "OidcAuthorizer",
            handler=self.authorizer_fn,
            identity_source="method.request.header.Authorization",
            # Same lifetime as the authorizer's config cache: an IdP change applies within 5 min
            results_cache_ttl=Duration.minutes(5),
        )
        admin_auth = apigw.CognitoUserPoolsAuthorizer(
            self,
            "AdminAuthorizer",
            cognito_user_pools=[self.user_pool],
            identity_source="method.request.header.Authorization",
            results_cache_ttl=Duration.seconds(0),
        )
        resources: dict[str, apigw.IResource] = {}

        def resource_for(path: str) -> apigw.IResource:
            node: apigw.IResource = self.api.root
            walked = ""
            for part in path.strip("/").split("/"):
                walked += f"/{part}"
                if walked not in resources:
                    resources[walked] = node.add_resource(part)
                node = resources[walked]
            return node

        cognito_kind = apigw.AuthorizationType.COGNITO
        auth_routes = {r: f for r, f in ADMIN_ROUTES.items() if r in ADMIN_AUTH_ROUTES}
        other_admin = {r: f for r, f in ADMIN_ROUTES.items() if r not in ADMIN_AUTH_ROUTES}
        groups = (
            (SERVICE_ROUTES, self.service_fn, apigw.AuthorizationType.CUSTOM, service_auth),
            (other_admin, self.admin_fn, cognito_kind, admin_auth),
            (auth_routes, self.admin_auth_fn, cognito_kind, admin_auth),
        )
        for routes, fn, kind, authorizer in groups:
            # no console test-invoke permissions: they double the Lambda policy (20 KB limit)
            integration = apigw.LambdaIntegration(fn, proxy=True, allow_test_invoke=False)
            for path, methods in split_routes(routes).items():
                for method in methods:
                    m = resource_for(path).add_method(
                        method,
                        integration,
                        authorization_type=kind,
                        authorizer=authorizer,
                        request_validator=validator,
                    )
                    if kind is apigw.AuthorizationType.CUSTOM:
                        Validations.of(m).acknowledge(
                            Acknowledgment(
                                id="AwsSolutions-COG4",
                                reason="Service route: OIDC Lambda authorizer for the external "
                                "IdP chosen in the portal (existing Cognito pool or Auth0).",
                            )
                        )
        if origins:
            self._cors(resources, routes=[*SERVICE_ROUTES, *ADMIN_ROUTES], origins=origins)
        for method in self.api.methods:  # OPTIONS included: validation covers the whole API
            cfn_method = method.node.default_child
            if isinstance(cfn_method, apigw.CfnMethod):
                cfn_method.request_validator_id = validator.request_validator_id
        Validations.of(self.api.node.find_child("CloudWatchRole")).acknowledge(
            Acknowledgment(
                id="AwsSolutions::AwsSolutions-IAM4[Policy::arn:<AWS::Partition>:iam::aws:policy/"
                "service-role/AmazonAPIGatewayPushToCloudWatchLogs]",
                reason="Account role for API Gateway access logs (the AWS managed policy).",
            )
        )

    def _cors(self, resources: dict[str, apigw.IResource], routes, origins: list[str]) -> None:
        """OPTIONS preflight (MOCK, no authorizer) and CORS on the gateway's own errors."""
        for path in split_routes(routes):
            resources[path].add_cors_preflight(
                allow_origins=origins,
                allow_methods=["GET", "PUT", "POST", "DELETE"],
                allow_headers=["Authorization", "Content-Type"],
                max_age=Duration.hours(1),
                status_code=204,
            )
        # 401/403/429 from the gateway (authorizer, WAF, throttling): without these headers the
        # browser sees a CORS error and the portal cannot renew the session
        allow_origin = f"'{origins[0]}'" if len(origins) == 1 else "method.request.header.Origin"
        headers = {
            "Access-Control-Allow-Origin": allow_origin,
            "Access-Control-Allow-Headers": CORS_HEADERS,
            "Access-Control-Allow-Methods": CORS_METHODS,
        }
        self.api.add_gateway_response(
            "Default4xx", type=apigw.ResponseType.DEFAULT_4_XX, response_headers=headers
        )
        self.api.add_gateway_response(
            "Default5xx", type=apigw.ResponseType.DEFAULT_5_XX, response_headers=headers
        )

    def _waf(self, c: EnvConfig) -> None:
        def visibility(name: str) -> wafv2.CfnWebACL.VisibilityConfigProperty:
            return wafv2.CfnWebACL.VisibilityConfigProperty(
                cloud_watch_metrics_enabled=True, metric_name=name, sampled_requests_enabled=True
            )

        rules = [
            wafv2.CfnWebACL.RuleProperty(
                name="RateLimitPerIp",
                priority=0,
                action=wafv2.CfnWebACL.RuleActionProperty(block={}),
                statement=wafv2.CfnWebACL.StatementProperty(
                    rate_based_statement=wafv2.CfnWebACL.RateBasedStatementProperty(
                        limit=c.waf.rate_limit_per_5min,
                        aggregate_key_type="IP",
                        evaluation_window_sec=300,
                    )
                ),
                visibility_config=visibility("RateLimitPerIp"),
            )
        ]
        if c.waf.managed_rules:
            for i, name in enumerate(
                (
                    "AWSManagedRulesCommonRuleSet",
                    "AWSManagedRulesKnownBadInputsRuleSet",
                    "AWSManagedRulesAmazonIpReputationList",
                ),
                start=1,
            ):
                rules.append(
                    wafv2.CfnWebACL.RuleProperty(
                        name=name,
                        priority=i,
                        override_action=wafv2.CfnWebACL.OverrideActionProperty(none={}),
                        statement=wafv2.CfnWebACL.StatementProperty(
                            managed_rule_group_statement=wafv2.CfnWebACL.ManagedRuleGroupStatementProperty(
                                vendor_name="AWS", name=name
                            )
                        ),
                        visibility_config=visibility(name),
                    )
                )
        acl = wafv2.CfnWebACL(
            self,
            "WebAcl",
            name=c.resource_name("api"),
            scope="REGIONAL",
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            rules=rules,
            visibility_config=visibility(c.resource_name("api")),
        )
        wafv2.CfnWebACLAssociation(
            self,
            "WebAclAssociation",
            resource_arn=(
                f"arn:aws:apigateway:{self.region}::/restapis/{self.api.rest_api_id}"
                f"/stages/{self.api.deployment_stage.stage_name}"
            ),
            web_acl_arn=acl.attr_arn,
        )
