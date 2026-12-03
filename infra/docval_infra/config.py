# SPDX-License-Identifier: Apache-2.0
"""Per-environment config: infra/config/<env>.yaml (only example.yaml is versioned).

    cdk synth -c env=dev        -> infra/config/dev.yaml
    make deploy ENV=client-a    -> infra/config/client-a.yaml

`account` is a guard: if the active credentials belong to another account, the deploy aborts.
The service IdP is NOT here: the admin chooses it in the portal at runtime (SSM). Until then the
service routes answer 401 (fail-closed). The admin routes always use the Cognito pool of the stack.
"""

from __future__ import annotations

import math
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from docval.fastgate.settings import FastGateSettings

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
ENV_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
CHANNEL_RE = r"^[a-z0-9][a-z0-9_-]{0,31}$"


class ConfigError(Exception):
    """Configuration error with a clear message for the user."""


ROLE_ARN_RE = re.compile(r"^arn:aws:iam::\d{12}:role/[A-Za-z0-9+=,.@_/-]{1,512}$")
SNS_ARN_RE = r"^arn:aws:sns:[a-z0-9-]+:\d{12}:[A-Za-z0-9_-]{1,256}$"
EMAIL_RE = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def _check_role_arns(arns: list[str], field: str) -> None:
    for arn in arns:
        if not ROLE_ARN_RE.match(arn):
            raise ValueError(f"{field}: invalid IAM role ARN {arn!r}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BedrockConfig(_Strict):
    validation_model: str = Field(min_length=3)  # agent (Claude Sonnet, inference profile)
    embedding_model: str = Field(default="amazon.titan-embed-text-v2:0", min_length=3)
    embedding_dimensions: Literal[256, 512, 1024] = 1024


class PipelineSource(StrEnum):
    S3 = "s3"
    CODECONNECTIONS = "codeconnections"
    CODECOMMIT = "codecommit"


class PipelineConfig(_Strict):
    enabled: bool = False
    source: PipelineSource = PipelineSource.S3
    branch: str = "main"
    connection_arn: str | None = None
    repository: str | None = None
    s3_object_key: str = "source/doc-validator.zip"
    # Customer managed key (rotation on) for the CI artifact bucket; false = S3-managed keys
    ci_bucket_kms: bool = False

    @model_validator(mode="after")
    def _check_source(self) -> Self:
        if self.source is PipelineSource.CODECONNECTIONS:
            if not self.connection_arn or not self.repository:
                raise ValueError("codeconnections needs connection_arn and repository")
            if not self.connection_arn.startswith("arn:aws:code"):
                raise ValueError("connection_arn does not look like a CodeConnections ARN")
        if self.source is PipelineSource.CODECOMMIT and not self.repository:
            raise ValueError("codecommit needs repository")
        return self


class StorageConfig(_Strict):
    retention_days: int = Field(default=30, ge=1, le=365)  # uploaded PDFs are deleted after N days
    record_ttl_days: int = Field(default=90, ge=1, le=3650)  # request records in DynamoDB
    # Origins of the clients that POST with the presigned form (besides the admin portal)
    cors_allowed_origins: list[str] = Field(default_factory=list)
    # Upload size limit: S3 enforces it in the presigned POST policy; FastGate re-checks it.
    # Max 100 MiB: FastGate loads the whole PDF in memory.
    max_upload_bytes: int = Field(default=104857600, ge=1048576, le=104857600)
    removal: Literal["retain", "destroy"] = "retain"  # destroy: only for sandboxes
    # Intermediate results under work/ expire sooner than the PDFs; null = min(7, retention_days)
    work_retention_days: int | None = Field(default=None, ge=1, le=365)

    @property
    def effective_work_retention_days(self) -> int:
        if self.work_retention_days is not None:
            return self.work_retention_days
        return min(7, self.retention_days)

    @model_validator(mode="after")
    def _check_work_retention(self) -> Self:
        if self.work_retention_days is not None and self.work_retention_days > self.retention_days:
            raise ValueError("work_retention_days cannot be greater than retention_days")
        return self

    @model_validator(mode="after")
    def _check_origins(self) -> Self:
        for o in self.cors_allowed_origins:
            if o == "*" or not re.match(r"^https?://[^/*]+$", o):
                raise ValueError(f"invalid CORS origin: {o!r} (no wildcards or paths)")
            if o.startswith("http://") and not re.match(
                r"^http://(localhost|127\.0\.0\.1)(:\d+)?$", o
            ):
                raise ValueError(f"CORS origin without HTTPS: {o!r} (http only on localhost)")
        return self


class AuthConfig(_Strict):
    """Deployer allowlist of the service IdP: the admin API cannot edit it (T016, T017).
    Empty `allowed_issuers` keeps any valid issuer (backward compatible)."""

    allowed_issuers: list[str] = Field(default_factory=list, max_length=20)
    allowed_token_hosts: list[str] = Field(default_factory=list, max_length=20)
    # T018: when true the auth secret gets a resource policy that denies reads and writes to every
    # principal except the admin-auth Lambda role and `secret_allowed_role_arns` (the pipeline
    # VerifyAuth role must be listed). Default false = today's behavior.
    restrict_secret_access: bool = False
    secret_allowed_role_arns: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _check_entries(self) -> Self:
        _check_role_arns(self.secret_allowed_role_arns, "auth.secret_allowed_role_arns")
        for issuer in self.allowed_issuers:
            if not re.match(r"^https://[A-Za-z0-9.-]+(/[A-Za-z0-9._-]+)?/?$", issuer):
                raise ValueError(f"invalid issuer: {issuer!r} (https, no wildcards)")
        for host in self.allowed_token_hosts:
            if not re.match(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}$", host):
                raise ValueError(f"invalid token host: {host!r} (lowercase DNS name, no wildcards)")
        return self


class EvalConfig(_Strict):
    primary_threshold: float = Field(default=0.95, gt=0.0, le=1.0)


class ApiConfig(_Strict):
    throttle_rate: int = Field(default=10, ge=1, le=1000)
    throttle_burst: int = Field(default=20, ge=1, le=2000)
    authorizer_reserved_concurrency: int | None = Field(default=None, ge=1, le=1000)


class WafConfig(_Strict):
    enabled: bool = True
    rate_limit_per_5min: int = Field(default=1000, ge=10, le=100000)
    managed_rules: bool = True  # Common, KnownBadInputs and AmazonIpReputation


class AdminConfig(_Strict):
    group: str = Field(default="admins", pattern=r"^[A-Za-z0-9._-]{1,64}$")
    mfa: Literal["optional", "required"] = "optional"


class ProcessingConfig(_Strict):
    map_concurrency: int = Field(default=4, ge=1, le=10)
    default_seconds_per_document: int = Field(default=20, ge=1, le=600)
    screen_on_upload: bool = True  # the agent screens what FastGate lets through (memes...)
    min_type_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    fastgate_reserved_concurrency: int | None = Field(default=None, ge=1, le=1000)
    # Documents per client id and UTC day (API answers 429 QUOTA_EXCEEDED); 0 or null = unlimited
    max_documents_per_client_per_day: int | None = Field(default=1000, ge=0, le=1_000_000)


class EventsConfig(_Strict):
    # One example rule per channel (no target): consumers copy the pattern or attach a target
    example_channels: list[str] = Field(default_factory=lambda: ["ses", "whatsapp", "sms", "api"])
    audit_retention_days: int = Field(default=90, ge=1, le=3653)
    # Bus policy: only the processing Lambdas (+ publisher_role_arns) may call PutEvents on it
    restrict_publishers: bool = True
    publisher_role_arns: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _check(self) -> Self:
        bad = [c for c in self.example_channels if not re.match(CHANNEL_RE, c)]
        if bad:
            raise ValueError(f"invalid channel labels {bad}")
        _check_role_arns(self.publisher_role_arns, "publisher_role_arns")
        return self


class AlertsConfig(_Strict):
    """Optional AlertsStack: SNS topic (own CMK, or yours), EventBridge rules and CloudWatch
    alarms. Off by default: nothing is created."""

    enabled: bool = False
    topic_arn: str | None = Field(default=None, pattern=SNS_ARN_RE)  # your own topic (no CMK here)
    email: str | None = Field(default=None, pattern=EMAIL_RE)  # subscription of the created topic
    parameter_change_rule: bool = True
    secret_read_rule: bool = True
    # Roles that may read the IdP secret without an alert (the auth Lambda is always allowed)
    secret_read_allowed_role_arns: list[str] = Field(default_factory=list, max_length=20)
    authorizer_errors_per_5min: int = Field(default=5, ge=1, le=100000)
    api_4xx_per_5min: int = Field(default=100, ge=1, le=1000000)
    waf_blocked_per_5min: int = Field(default=100, ge=1, le=1000000)
    executions_started_per_hour: int = Field(default=200, ge=1, le=1000000)
    bedrock_throttles_per_5min: int = Field(default=1, ge=1, le=100000)
    put_events_failures_per_5min: int = Field(default=1, ge=1, le=100000)
    monthly_budget_usd: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.email and self.topic_arn:
            raise ValueError("alerts.email and alerts.topic_arn are mutually exclusive")
        if self.monthly_budget_usd is not None and not self.email:
            raise ValueError("alerts.monthly_budget_usd needs alerts.email")
        _check_role_arns(self.secret_read_allowed_role_arns, "secret_read_allowed_role_arns")
        return self


class CloudTrailConfig(_Strict):
    # Creates a trail + bucket. Leave false if the account already has a trail.
    create: bool = False
    retention_days: int = Field(default=365, ge=30, le=3650)


class IamConfig(_Strict):
    # Permission boundary on every Lambda role (one managed policy per stack). Off by default.
    permission_boundary: bool = False


class FeatureFlag(_Strict):
    enabled: bool = True


class PortalConfig(FeatureFlag):
    # Only these roles may write outside branding/* in the portal bucket (empty = no extra policy)
    writer_role_arns: list[str] = Field(default_factory=list, max_length=20)
    # Exact API host for the CSP connect-src, e.g. abc123.execute-api.us-east-1.amazonaws.com;
    # null keeps the *.execute-api wildcard (the id is only known after the first deploy)
    api_host: str | None = Field(
        default=None, pattern=r"^[a-z0-9]+\.execute-api\.[a-z0-9-]+\.amazonaws\.com$"
    )

    @model_validator(mode="after")
    def _check_writers(self) -> Self:
        _check_role_arns(self.writer_role_arns, "portal.writer_role_arns")
        return self


class ExamplesConfig(_Strict):
    enabled: bool = False  # examples/notification-consumer (rule channels=[whatsapp] + Lambda)


class EnvConfig(_Strict):
    env_name: str
    account: str = Field(pattern=r"^\d{12}$")
    region: str = Field(pattern=r"^[a-z]{2}(-[a-z]+)+-\d$")
    prefix: str = Field(pattern=r"^[a-z][a-z0-9-]{2,30}$")
    aws_profile: str | None = None  # only the Makefile default; AWS_PROFILE wins
    language: Literal["es", "en"] = "es"
    bedrock: BedrockConfig
    storage: StorageConfig = StorageConfig()
    pipeline: PipelineConfig = PipelineConfig()
    eval: EvalConfig = EvalConfig()
    api: ApiConfig = ApiConfig()
    waf: WafConfig = WafConfig()
    auth: AuthConfig = AuthConfig()
    admin: AdminConfig = AdminConfig()
    processing: ProcessingConfig = ProcessingConfig()
    fastgate: FastGateSettings = FastGateSettings()
    events: EventsConfig = EventsConfig()
    iam: IamConfig = IamConfig()
    alerts: AlertsConfig = AlertsConfig()
    cloudtrail: CloudTrailConfig = CloudTrailConfig()
    knowledge_base: FeatureFlag = FeatureFlag()
    portal: PortalConfig = PortalConfig()
    examples: ExamplesConfig = ExamplesConfig()
    tags: dict[str, str] = Field(default_factory=dict)

    @property
    def all_tags(self) -> dict[str, str]:
        return {**self.tags, "Project": "doc-validator", "Env": self.env_name}

    def resource_name(self, suffix: str) -> str:
        return f"{self.prefix}-{suffix}"

    @property
    def documents_bucket(self) -> str:
        return self.resource_name(f"documents-{self.account}")

    @property
    def samples_bucket(self) -> str:
        return self.resource_name(f"samples-{self.account}")

    @property
    def portal_bucket(self) -> str:
        return self.resource_name(f"portal-{self.account}")

    @property
    def cognito_domain_prefix(self) -> str:
        return self.resource_name(self.account)

    @property
    def cognito_domain(self) -> str:
        return f"{self.cognito_domain_prefix}.auth.{self.region}.amazoncognito.com"

    @property
    def auth_parameter(self) -> str:
        return f"/{self.prefix}/auth/service"

    @property
    def auth_secret_name(self) -> str:
        return f"{self.prefix}/auth/service-client"

    @property
    def event_bus_name(self) -> str:
        return self.resource_name("idp-events")

    @property
    def local_dev_origins(self) -> list[str]:
        return [o for o in self.storage.cors_allowed_origins if o.startswith("http://")]

    @property
    def fastgate_runtime(self) -> FastGateSettings:
        """FastGate settings for the Lambdas: `storage.max_upload_bytes` is the one size limit."""
        mb = math.ceil(self.storage.max_upload_bytes / 1048576)
        return self.fastgate.model_copy(update={"max_file_mb": mb})


def config_path(env_name: str, config_dir: Path = CONFIG_DIR) -> Path:
    return config_dir / f"{env_name}.yaml"


def load_config(env_name: str | None, config_dir: Path = CONFIG_DIR) -> EnvConfig:
    if not env_name:
        raise ConfigError(
            "Missing environment. Use: cdk synth -c env=<name> or make <target> ENV=<name>"
        )
    if not ENV_NAME_RE.match(env_name):
        raise ConfigError(f"Invalid environment name: {env_name!r} (lowercase, digits and -)")
    path = config_path(env_name, config_dir)
    if not path.exists():
        raise ConfigError(f"{path} does not exist. Copy infra/config/example.yaml to {path.name}.")
    try:
        raw = yaml.safe_load(path.read_text("utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: invalid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path.name}: a mapping was expected at the root")
    raw.pop("env_name", None)  # the file name defines it
    try:
        return EnvConfig.model_validate({"env_name": env_name, **raw})
    except ValidationError as exc:
        raise ConfigError(f"{path.name}: invalid configuration:\n{exc}") from exc


DEV_ENV_NAME = "dev"


def issuer_allowlist_finding(config: EnvConfig) -> tuple[str, str] | None:
    """Empty `auth.allowed_issuers`: ("WARN", msg) in `dev`, ("FAIL", msg) in any other env.
    None when the allowlist is set. Used by `make preflight` and the pipeline config step."""
    if config.auth.allowed_issuers:
        return None
    msg = (
        "auth.allowed_issuers is empty: the portal can set ANY issuer as the IdP. "
        f"Set it in infra/config/{config.env_name}.yaml"
    )
    return ("WARN" if config.env_name == DEV_ENV_NAME else "FAIL", msg)


def assert_account(config: EnvConfig, actual_account: str) -> None:
    if config.account != actual_account:
        raise ConfigError(
            f"Environment '{config.env_name}' expects account {config.account}, but the current "
            f"credentials belong to {actual_account}. Aborting."
        )
