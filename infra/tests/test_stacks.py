# SPDX-License-Identifier: Apache-2.0
"""Synth of every stack (cdk-nag included) and the security invariants of the solution."""

from __future__ import annotations

import json

import pytest
from synth_helpers import actions_of, resources_of, statements, synth_app, template

from docval.api.admin import ROUTES as ADMIN_ROUTES
from docval.api.service import ROUTES as SERVICE_ROUTES
from docval.events import DETAIL_TYPES


@pytest.fixture(scope="module")
def stacks(tmp_path_factory):
    return synth_app(tmp_path_factory.mktemp("synth"))


def test_stack_set(stacks):
    assert set(stacks) == {"portal", "storage", "events", "knowledge", "processing", "api"}


def test_buckets_are_private_and_encrypted(stacks):
    for name in ("storage", "portal"):
        for bucket in template(stacks[name]).find_resources("AWS::S3::Bucket").values():
            props = bucket["Properties"]
            assert props["PublicAccessBlockConfiguration"] == {
                "BlockPublicAcls": True,
                "BlockPublicPolicy": True,
                "IgnorePublicAcls": True,
                "RestrictPublicBuckets": True,
            }
            assert props["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    storage = template(stacks["storage"])
    for logical, bucket in storage.find_resources("AWS::S3::Bucket").items():
        if "AccessLogs" not in logical:
            rule = bucket["Properties"]["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]
            assert rule["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "aws:kms"


def test_tables_and_secret(stacks):
    tpl = template(stacks["storage"])
    tables = tpl.find_resources("AWS::DynamoDB::GlobalTable")
    assert len(tables) == 2
    for t in tables.values():
        replica = t["Properties"]["Replicas"][0]
        assert replica["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"]
    secret = next(iter(tpl.find_resources("AWS::SecretsManager::Secret").values()))
    assert secret["Properties"]["Name"] == "docval-dev/auth/service-client"


def test_audit_rule_sends_every_event_to_cloudwatch(stacks):
    tpl = template(stacks["events"])
    rules = tpl.find_resources("AWS::Events::Rule")
    audit = next(r for k, r in rules.items() if k.startswith("Audit"))
    assert audit["Properties"]["EventPattern"]["detail-type"] == list(DETAIL_TYPES)
    target = audit["Properties"]["Targets"][0]["Arn"]
    assert "AuditLogs" in json.dumps(target)
    channels = [r for k, r in rules.items() if k.startswith("Channel")]
    assert len(channels) == 4 and all("Targets" not in r["Properties"] for r in channels)
    assert tpl.find_resources("AWS::Lambda::Function") == {}  # no custom resources


def test_access_log_records_the_caller(stacks):
    stage = next(iter(template(stacks["api"]).find_resources("AWS::ApiGateway::Stage").values()))
    fmt = json.loads(stage["Properties"]["AccessLogSetting"]["Format"])
    assert fmt["principal"] == "$context.authorizer.principalId"
    assert fmt["adminSub"] == "$context.authorizer.claims.sub"


def test_every_method_has_an_authorizer(stacks):
    """Fail-closed: no route is deployed without an authorizer (only the CORS preflight)."""
    tpl = template(stacks["api"])
    methods = tpl.find_resources("AWS::ApiGateway::Method")
    seen = 0
    for m in methods.values():
        p = m["Properties"]
        if p["HttpMethod"] == "OPTIONS":
            assert p["Integration"]["Type"] == "MOCK"
            continue
        seen += 1
        assert p["AuthorizationType"] in ("CUSTOM", "COGNITO_USER_POOLS"), p
        assert "AuthorizerId" in p
    assert seen == len(SERVICE_ROUTES) + len(ADMIN_ROUTES)


def test_service_and_admin_use_their_own_authorizer(stacks):
    tpl = template(stacks["api"])
    authorizers = tpl.find_resources("AWS::ApiGateway::Authorizer")
    kinds = {a["Properties"]["Type"]: logical for logical, a in authorizers.items()}
    assert set(kinds) == {"TOKEN", "COGNITO_USER_POOLS"}
    resources = tpl.find_resources("AWS::ApiGateway::Resource")
    for m in tpl.find_resources("AWS::ApiGateway::Method").values():
        p = m["Properties"]
        if p["HttpMethod"] == "OPTIONS":
            continue
        ref = p["ResourceId"]["Ref"]
        parent = resources[ref]["Properties"]
        under_admin = _root_part(resources, ref) == "admin"
        expected = kinds["COGNITO_USER_POOLS"] if under_admin else kinds["TOKEN"]
        assert p["AuthorizerId"] == {"Ref": expected}, parent["PathPart"]


def _root_part(resources: dict, ref: str) -> str:
    node = resources[ref]["Properties"]
    while "Ref" in node["ParentId"]:
        node = resources[node["ParentId"]["Ref"]]["Properties"]
    return node["PathPart"]


def test_authorizer_only_reads_its_parameter(stacks):
    tpl = template(stacks["api"])
    fn_roles = {
        k: v for k, v in tpl.find_resources("AWS::IAM::Policy").items() if "ServiceAuthorizer" in k
    }
    sts = [s for p in fn_roles.values() for s in p["Properties"]["PolicyDocument"]["Statement"]]
    ssm = next(s for s in sts if s.get("Sid") == "ReadServiceAuthConfig")
    assert actions_of(ssm) == ["ssm:GetParameter"]
    assert "parameter/docval-dev/auth/service" in json.dumps(ssm["Resource"])


def test_least_privilege_bedrock(stacks):
    sts = statements(template(stacks["processing"]))
    retrieve = [s for s in sts if "bedrock:Retrieve" in actions_of(s)]
    assert retrieve and all("KnowledgeBase" in json.dumps(resources_of(s)) for s in retrieve)
    invoke = [s for s in sts if "bedrock:InvokeModel" in actions_of(s)]
    for s in invoke:
        for r in resources_of(s):
            assert "inference-profile/us.anthropic.claude" in r or "foundation-model/anthropic" in r


def test_secrets_never_reach_the_service_lambda(stacks):
    tpl = template(stacks["api"])
    policies = tpl.find_resources("AWS::IAM::Policy")
    for logical, p in policies.items():
        text = json.dumps(p)
        if "ServiceApi" in logical:
            assert "secretsmanager" not in text and "ssm:" not in text
        if "AdminApi" in logical:
            assert "secretsmanager" not in text and "ssm:" not in text
        if "AdminAuthApi" in logical:
            assert "secretsmanager:PutSecretValue" in text
    holders = [k for k, p in policies.items() if "secretsmanager:PutSecretValue" in json.dumps(p)]
    assert len(holders) == 1 and "AdminAuthApi" in holders[0]


def test_examples_stack_is_opt_in(tmp_path):
    stacks = synth_app(
        tmp_path, replace=[("examples:\n  enabled: false", "examples:\n  enabled: true")]
    )
    tpl = template(stacks["examples"])
    rule = next(iter(tpl.find_resources("AWS::Events::Rule").values()))
    assert rule["Properties"]["EventPattern"] == {
        "source": ["docval"],
        "detail": {"channels": ["whatsapp"]},
    }


def test_minimal_deployment_without_kb_or_portal(tmp_path):
    stacks = synth_app(
        tmp_path,
        replace=[("knowledge_base:\n  enabled: true", "knowledge_base:\n  enabled: false"),
                 ("portal:\n  enabled: true", "portal:\n  enabled: false")],
    )  # fmt: skip
    assert "knowledge" not in stacks and "portal" not in stacks
    text = json.dumps(template(stacks["processing"]).to_json())
    assert "KNOWLEDGE_BASE_ID" not in text


def test_pipeline_wraps_the_same_stacks(tmp_path):
    stacks = synth_app(
        tmp_path, replace=[("pipeline:\n  enabled: false", "pipeline:\n  enabled: true")]
    )
    assert {"pipeline", "storage", "api", "processing"} <= set(stacks)
    assert stacks["api"].stack_name == "docval-dev-api"  # same name as with `make deploy`
    tpl = template(stacks["pipeline"])
    text = json.dumps(tpl.to_json())
    for step in ("ci_eval_gate.py", "smoke_api.py", "npm test", "audit_deps.py"):
        assert step in text, step


def test_auth_allowlist_reaches_admin_and_authorizer(tmp_path):
    stacks = synth_app(
        tmp_path,
        replace=[
            ("  allowed_issuers: []", "  allowed_issuers: [https://tenant.example.auth0.com/]"),
            ("  allowed_token_hosts: []", "  allowed_token_hosts: [login.example.com]"),
        ],
    )
    fns = template(stacks["api"]).find_resources("AWS::Lambda::Function")
    assert not [k for k in fns if "AdminApi" in k and "AUTH_ALLOWED" in json.dumps(fns[k])]
    for part, names in (
        ("AdminAuthApi", {"AUTH_ALLOWED_ISSUERS", "AUTH_ALLOWED_TOKEN_HOSTS"}),
        ("ServiceAuthorizer", {"AUTH_ALLOWED_ISSUERS"}),
    ):
        (fn,) = [v for k, v in fns.items() if part in k]
        env = fn["Properties"]["Environment"]["Variables"]
        assert names <= set(env)
        assert json.loads(env["AUTH_ALLOWED_ISSUERS"]) == ["https://tenant.example.auth0.com/"]
    assert json.loads(env_of(fns, "AdminAuthApi")["AUTH_ALLOWED_TOKEN_HOSTS"]) == [
        "login.example.com"
    ]


def env_of(fns: dict, part: str) -> dict:
    return next(v for k, v in fns.items() if part in k)["Properties"]["Environment"]["Variables"]


def _dir(base, name):
    (base / name).mkdir()
    return base / name


def test_fastgate_reserved_concurrency_only_when_configured(tmp_path):
    def gate_props(stacks):
        fns = template(stacks["processing"]).find_resources("AWS::Lambda::Function")
        return next(v for k, v in fns.items() if "FastGate" in k)["Properties"]

    assert "ReservedConcurrentExecutions" not in gate_props(synth_app(_dir(tmp_path, "a")))
    line = "  default_seconds_per_document: 20"
    stacks = synth_app(
        _dir(tmp_path, "b"), replace=[(line, f"{line}\n  fastgate_reserved_concurrency: 7")]
    )
    assert gate_props(stacks)["ReservedConcurrentExecutions"] == 7


def test_upload_limit_reaches_the_lambdas_and_cors_allows_post(tmp_path):
    stacks = synth_app(
        tmp_path, replace=[("  max_upload_bytes: 104857600", "  max_upload_bytes: 5242880")]
    )
    api_fns = template(stacks["api"]).find_resources("AWS::Lambda::Function")
    assert env_of(api_fns, "ServiceApi")["MAX_UPLOAD_BYTES"] == "5242880"
    assert json.loads(env_of(api_fns, "AdminApi")["FASTGATE_SETTINGS"])["max_file_mb"] == 5
    proc_fns = template(stacks["processing"]).find_resources("AWS::Lambda::Function")
    gate = env_of(proc_fns, "FastGate")
    assert gate["MAX_UPLOAD_BYTES"] == "5242880"
    assert json.loads(gate["FASTGATE_SETTINGS"])["max_file_mb"] == 5
    buckets = template(stacks["storage"]).find_resources("AWS::S3::Bucket")
    (docs,) = [b for k, b in buckets.items() if "Documents" in k]
    rule = docs["Properties"]["CorsConfiguration"]["CorsRules"][0]
    assert set(rule["AllowedMethods"]) == {"PUT", "POST"}
    assert "*" not in rule["AllowedHeaders"]


def test_daily_quota_reaches_service_and_admin_lambdas(tmp_path):
    line = "  max_documents_per_client_per_day: 1000"
    for name, new, expected in (("a", line, "1000"), ("b", line.replace("1000", "null"), "0")):
        stacks = synth_app(_dir(tmp_path, name), replace=[(line, new)])
        fns = template(stacks["api"]).find_resources("AWS::Lambda::Function")
        for part in ("ServiceApi", "AdminApi"):
            assert env_of(fns, part)["MAX_DOCUMENTS_PER_CLIENT_PER_DAY"] == expected


def test_authorizer_reserved_concurrency_only_when_configured(tmp_path):
    def auth_props(stacks):
        fns = template(stacks["api"]).find_resources("AWS::Lambda::Function")
        return next(v for k, v in fns.items() if "ServiceAuthorizer" in k)["Properties"]

    assert "ReservedConcurrentExecutions" not in auth_props(synth_app(_dir(tmp_path, "a")))
    line = "  throttle_burst: 20"
    stacks = synth_app(
        _dir(tmp_path, "b"), replace=[(line, f"{line}\n  authorizer_reserved_concurrency: 9")]
    )
    assert auth_props(stacks)["ReservedConcurrentExecutions"] == 9


def test_admin_auth_lambda_has_only_the_idp_permissions(stacks):
    policies = template(stacks["api"]).find_resources("AWS::IAM::Policy")
    (auth,) = [p for k, p in policies.items() if "AdminAuthApi" in k]
    actions = {
        a for st in auth["Properties"]["PolicyDocument"]["Statement"] for a in actions_of(st)
    }
    assert {"ssm:GetParameter", "ssm:PutParameter", "secretsmanager:PutSecretValue"} <= actions
    assert not {a for a in actions if a.startswith(("s3:", "textract:", "bedrock:", "states:"))}
    fns = template(stacks["api"]).find_resources("AWS::Lambda::Function")
    assert not {"AUTH_SECRET_ID", "AUTH_CONFIG_PARAMETER"} & set(env_of(fns, "AdminApi"))


def test_auth_settings_routes_go_to_the_admin_auth_lambda(stacks):
    tpl = template(stacks["api"])
    methods = tpl.find_resources("AWS::ApiGateway::Method")
    authorizers = tpl.find_resources("AWS::ApiGateway::Authorizer")
    cognito = next(k for k, v in authorizers.items() if "AdminAuthorizer" in k)
    seen = 0
    for m in methods.values():
        props = m["Properties"]
        uri = json.dumps(props.get("Integration", {}).get("Uri", ""))
        if "AdminAuthApi" in uri:
            seen += 1
            assert props["AuthorizationType"] == "COGNITO_USER_POOLS"
            assert cognito in json.dumps(props["AuthorizerId"])
    assert seen == 3


def test_permission_boundary_is_off_by_default_and_attached_when_enabled(tmp_path):
    def role_boundaries(stacks, name):
        tpl = template(stacks[name])
        roles = tpl.find_resources("AWS::IAM::Role")
        lambda_roles = [
            r for r in roles.values()
            if "lambda.amazonaws.com" in json.dumps(r["Properties"]["AssumeRolePolicyDocument"])
        ]  # fmt: skip
        return tpl, lambda_roles

    off = synth_app(_dir(tmp_path, "a"))
    for name in ("api", "processing"):
        tpl, roles = role_boundaries(off, name)
        assert roles and not any("PermissionsBoundary" in r["Properties"] for r in roles)
        assert not tpl.find_resources("AWS::IAM::ManagedPolicy")
    on = synth_app(
        _dir(tmp_path, "b"),
        replace=[("  permission_boundary: false", "  permission_boundary: true")],
    )
    for name in ("api", "processing"):
        tpl, roles = role_boundaries(on, name)
        (policy,) = tpl.find_resources("AWS::IAM::ManagedPolicy").values()
        document = policy["Properties"]["PolicyDocument"]["Statement"]
        assert any(st["Effect"] == "Deny" and "iam:*" in st["Action"] for st in document)
        assert roles and all("PermissionsBoundary" in r["Properties"] for r in roles)


def _types(tpl, kind):
    return tpl.find_resources(kind)


def test_bus_policy_denies_publishers_outside_the_processing_roles(stacks):
    tpl = template(stacks["processing"])
    (policy,) = _types(tpl, "AWS::Events::EventBusPolicy").values()
    st = policy["Properties"]["Statement"]
    assert st["Effect"] == "Deny" and st["Principal"] == "*"
    assert st["Action"] == "events:PutEvents"
    allowed = st["Condition"]["ArnNotEquals"]["aws:PrincipalArn"]
    text = json.dumps(allowed)
    for part in ("FastGate", "ValidateDocument", "ScreenDocument", "Workflow"):
        assert part in text, part
    assert len(allowed) == 4


def test_bus_policy_is_optional_and_accepts_extra_publishers(tmp_path):
    off = synth_app(
        _dir(tmp_path, "a"),
        replace=[("  restrict_publishers: true", "  restrict_publishers: false")],
    )
    assert not _types(template(off["processing"]), "AWS::Events::EventBusPolicy")
    extra = "arn:aws:iam::123456789012:role/my-publisher"
    on = synth_app(
        _dir(tmp_path, "b"),
        replace=[("publisher_role_arns: []", f"publisher_role_arns: [{extra}]")],
    )
    (policy,) = _types(template(on["processing"]), "AWS::Events::EventBusPolicy").values()
    assert (
        extra in policy["Properties"]["Statement"]["Condition"]["ArnNotEquals"]["aws:PrincipalArn"]
    )


def test_work_prefix_expires_sooner_than_documents(tmp_path):
    def rules(stacks):
        buckets = template(stacks["storage"]).find_resources("AWS::S3::Bucket")
        doc = next(b for k, b in buckets.items() if k.startswith("Documents"))
        return {r["Id"]: r for r in doc["Properties"]["LifecycleConfiguration"]["Rules"]}

    default = rules(synth_app(_dir(tmp_path, "a")))
    assert default["expire-work"]["ExpirationInDays"] == 7
    assert default["expire-work"]["Prefix"] == "work/"
    assert default["expire-documents"]["ExpirationInDays"] == 30
    short = rules(
        synth_app(_dir(tmp_path, "b"), replace=[("  retention_days: 30 ", "  retention_days: 3 ")])
    )
    assert short["expire-work"]["ExpirationInDays"] == 3
    custom = rules(
        synth_app(
            _dir(tmp_path, "c"),
            replace=[("  # work_retention_days: 7", "  work_retention_days: 2")],
        )
    )
    assert custom["expire-work"]["ExpirationInDays"] == 2


def test_audit_logs_are_kms_encrypted(stacks):
    group = next(iter(template(stacks["events"]).find_resources("AWS::Logs::LogGroup").values()))
    assert "KmsKeyId" in group["Properties"]
    keys = template(stacks["storage"]).find_resources("AWS::KMS::Key")
    (key,) = keys.values()
    statement = next(
        s for s in key["Properties"]["KeyPolicy"]["Statement"] if s.get("Sid") == "AuditLogGroup"
    )
    assert "logs." in json.dumps(statement["Principal"])
    arn = statement["Condition"]["ArnLike"]["kms:EncryptionContext:aws:logs:arn"]
    assert json.dumps(arn).endswith('/aws/events/docval-dev-idp-audit"')


def test_alerts_and_trail_are_off_by_default(stacks):
    assert "alerts" not in stacks and "trail" not in stacks


def _alerts_on(extra: str = ""):
    return [("  enabled: false               # true creates the alerts stack",
             "  enabled: true" + extra)]  # fmt: skip


def test_alerts_stack_with_own_topic(tmp_path):
    stacks = synth_app(_dir(tmp_path, "a"), replace=_alerts_on())
    assert "alerts" in stacks
    tpl = template(stacks["alerts"])
    (topic,) = _types(tpl, "AWS::SNS::Topic").values()
    assert "KmsMasterKeyId" in topic["Properties"]
    (key,) = _types(tpl, "AWS::KMS::Key").values()
    assert key["Properties"]["EnableKeyRotation"] is True
    policies = _types(tpl, "AWS::SNS::TopicPolicy").values()
    docs = [st for p in policies for st in p["Properties"]["PolicyDocument"]["Statement"]]
    assert any(st["Effect"] == "Deny" and "aws:SecureTransport" in json.dumps(st) for st in docs)
    for st in docs:
        assert (st.get("Principal") != "*" and st.get("Principal") != {"AWS": "*"}) or (
            st["Effect"] == "Deny"
        )
    assert not _types(tpl, "AWS::SNS::Subscription")
    assert not _types(tpl, "AWS::Budgets::Budget")


def test_alerts_rules_match_the_real_names(tmp_path):
    stacks = synth_app(_dir(tmp_path, "a"), replace=_alerts_on())
    rules = list(_types(template(stacks["alerts"]), "AWS::Events::Rule").values())
    by_source = {r["Properties"]["EventPattern"]["source"][0]: r["Properties"] for r in rules}
    assert by_source["aws.ssm"]["EventPattern"]["detail"]["name"] == ["/docval-dev/auth/service"]
    assert by_source["aws.ssm"]["EventPattern"]["detail-type"] == ["Parameter Store Change"]
    secret = by_source["aws.secretsmanager"]
    assert secret["State"] == "ENABLED_WITH_ALL_CLOUDTRAIL_MANAGEMENT_EVENTS"
    detail = secret["EventPattern"]["detail"]
    assert detail["eventName"] == ["GetSecretValue"]
    assert {"prefix": "docval-dev/auth/service-client"} in detail["requestParameters"]["secretId"]
    excluded = detail["userIdentity"]["sessionContext"]["sessionIssuer"]["arn"][0]["anything-but"]
    assert "AdminAuthApi" in json.dumps(excluded)
    assert all("Arn" in json.dumps(r["Targets"]) for r in by_source.values())


def test_alerts_alarms_use_the_expected_metrics(tmp_path):
    stacks = synth_app(_dir(tmp_path, "a"), replace=_alerts_on())
    alarms = _types(template(stacks["alerts"]), "AWS::CloudWatch::Alarm").values()
    metrics = {a["Properties"]["MetricName"]: a["Properties"] for a in alarms}
    assert set(metrics) == {
        "Errors", "4XXError", "BlockedRequests", "ExecutionsStarted",
        "InvocationThrottles", "PutEventsApproximateFailedCount",
    }  # fmt: skip
    dims = {k: {d["Name"]: d["Value"] for d in v.get("Dimensions", [])} for k, v in metrics.items()}
    assert dims["Errors"] == {"FunctionName": "docval-dev-authorizer"}
    assert dims["4XXError"] == {"ApiName": "docval-dev-api", "Stage": "v1"}
    assert dims["BlockedRequests"]["WebACL"] == "docval-dev-api"
    assert "docval-dev-request" in json.dumps(dims["ExecutionsStarted"])
    assert dims["InvocationThrottles"]["ModelId"].startswith("us.anthropic.")
    assert dims["PutEventsApproximateFailedCount"] == {}
    assert all(
        m["AlarmActions"] and m["TreatMissingData"] == "notBreaching" for m in metrics.values()
    )
    assert metrics["ExecutionsStarted"]["Period"] == 3600
    no_waf = synth_app(
        _dir(tmp_path, "b"),
        replace=[*_alerts_on(), ("waf:\n  enabled: true", "waf:\n  enabled: false")],
    )
    names = {
        a["Properties"]["MetricName"]
        for a in _types(template(no_waf["alerts"]), "AWS::CloudWatch::Alarm").values()
    }
    assert "BlockedRequests" not in names


def test_alerts_with_your_own_topic_creates_no_topic_or_key(tmp_path):
    topic = "arn:aws:sns:us-east-1:123456789012:my-topic"
    stacks = synth_app(
        _dir(tmp_path, "a"),
        replace=[("  enabled: false               # true creates the alerts stack",
                  f"  enabled: true\n  topic_arn: {topic}")],
    )  # fmt: skip
    tpl = template(stacks["alerts"])
    assert not _types(tpl, "AWS::SNS::Topic") and not _types(tpl, "AWS::KMS::Key")
    assert topic in json.dumps(tpl.to_json())


def test_alerts_email_and_budget_are_opt_in(tmp_path):
    stacks = synth_app(
        _dir(tmp_path, "a"),
        replace=_alerts_on("\n  email: ops@example.com\n  monthly_budget_usd: 50"),
    )
    tpl = template(stacks["alerts"])
    (sub,) = _types(tpl, "AWS::SNS::Subscription").values()
    assert sub["Properties"]["Protocol"] == "email"
    (budget,) = _types(tpl, "AWS::Budgets::Budget").values()
    notes = budget["Properties"]["NotificationsWithSubscribers"]
    assert sorted(n["Notification"]["Threshold"] for n in notes) == [80, 100]
    assert budget["Properties"]["Budget"]["BudgetLimit"]["Amount"] == 50


def test_trail_only_when_requested(tmp_path):
    stacks = synth_app(
        tmp_path,
        replace=[("cloudtrail:\n  create: false", "cloudtrail:\n  create: true")],
    )
    tpl = template(stacks["trail"])
    (bucket,) = _types(tpl, "AWS::S3::Bucket").values()
    assert bucket["Properties"]["PublicAccessBlockConfiguration"]["BlockPublicPolicy"] is True
    (trail,) = _types(tpl, "AWS::CloudTrail::Trail").values()
    assert (
        trail["Properties"]["IsMultiRegionTrail"] and trail["Properties"]["EnableLogFileValidation"]
    )


# --- Batch 4: portal hardening, logo, delete guard, secret policy, CI key, retention ------------
ROLE = "arn:aws:iam::123456789012:role/deployer"


def _portal_bucket_resource(stacks) -> dict:
    buckets = template(stacks["portal"]).find_resources("AWS::S3::Bucket")
    return next(b for k, b in buckets.items() if k.startswith("PortalSite"))["Properties"]


def _csp(stacks) -> str:
    headers = template(stacks["portal"]).find_resources("AWS::CloudFront::ResponseHeadersPolicy")
    (policy,) = headers.values()
    cfg = policy["Properties"]["ResponseHeadersPolicyConfig"]
    return cfg["SecurityHeadersConfig"]["ContentSecurityPolicy"]["ContentSecurityPolicy"]


def _policy_denies(stacks) -> list[dict]:
    out = []
    for p in template(stacks["portal"]).find_resources("AWS::S3::BucketPolicy").values():
        out += [
            s
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") == "DenyWritesOutsideAllowlist"
        ]
    return out


def test_portal_bucket_is_versioned_with_noncurrent_expiry(stacks):
    props = _portal_bucket_resource(stacks)
    assert props["VersioningConfiguration"]["Status"] == "Enabled"
    (rule,) = props["LifecycleConfiguration"]["Rules"]
    assert rule["NoncurrentVersionExpiration"]["NoncurrentDays"] == 30


def test_csp_wildcard_by_default_and_exact_api_host_when_set(stacks, tmp_path):
    assert "https://*.execute-api." in _csp(stacks)
    host = "abc123.execute-api.us-east-1.amazonaws.com"
    exact = synth_app(
        tmp_path,
        replace=[
            ("  # api_host: abc123.execute-api.us-east-1.amazonaws.com", f"  api_host: {host}")
        ],
    )
    csp = _csp(exact)
    assert f"https://{host}" in csp and "*.execute-api" not in csp


def test_portal_writer_deny_is_opt_in_and_spares_branding(stacks, tmp_path):
    assert _policy_denies(stacks) == []
    on = synth_app(tmp_path, replace=[("  writer_role_arns: []", f"  writer_role_arns: [{ROLE}]")])
    (deny,) = _policy_denies(on)
    assert deny["Effect"] == "Deny" and deny["Principal"] == {"AWS": "*"}
    assert set(actions_of(deny)) == {"s3:PutObject", "s3:DeleteObject"}
    assert deny["Condition"]["ArnNotLike"]["aws:PrincipalArn"] == [ROLE]
    assert "branding/*" in json.dumps(deny["NotResource"])


def _role_policy_text(tpl, part: str) -> str:
    return " ".join(
        json.dumps(p) for k, p in tpl.find_resources("AWS::IAM::Policy").items() if part in k
    )


def test_admin_role_writes_logos_and_scans_records_but_service_and_auth_do_not(stacks):
    tpl = template(stacks["api"])
    admin = _role_policy_text(tpl, "AdminApi").replace("AdminAuthApi", "")
    assert "PortalBranding" in admin and "dynamodb:Scan" in admin
    assert "/branding/*" in admin
    for part in ("ServiceApi", "AdminAuthApi"):
        text = _role_policy_text(tpl, part)
        assert "dynamodb:Scan" not in text and "PortalBranding" not in text
    fns = tpl.find_resources("AWS::Lambda::Function")
    assert "PORTAL_BUCKET_NAME" in env_of(fns, "AdminApi")
    assert "PORTAL_BUCKET_NAME" not in env_of(fns, "ServiceApi")


def test_logo_routes_need_the_portal_and_keep_their_authorizer(tmp_path):
    off = synth_app(tmp_path, replace=[("portal:\n  enabled: true", "portal:\n  enabled: false")])
    tpl = template(off["api"])
    fns = tpl.find_resources("AWS::Lambda::Function")
    assert "PORTAL_BUCKET_NAME" not in env_of(fns, "AdminApi")
    assert "PortalBranding" not in _role_policy_text(tpl, "AdminApi")
    for m in tpl.find_resources("AWS::ApiGateway::Method").values():
        props = m["Properties"]
        if props["HttpMethod"] != "OPTIONS":
            assert props["AuthorizationType"] != "NONE"


def test_secret_policy_only_with_restrict_secret_access(stacks, tmp_path):
    assert not template(stacks["api"]).find_resources("AWS::SecretsManager::ResourcePolicy")
    on = synth_app(
        tmp_path,
        replace=[
            ("  restrict_secret_access: false", "  restrict_secret_access: true"),
            ("  secret_allowed_role_arns: []", f"  secret_allowed_role_arns: [{ROLE}]"),
        ],
    )
    (policy,) = template(on["api"]).find_resources("AWS::SecretsManager::ResourcePolicy").values()
    text = json.dumps(policy["Properties"]["ResourcePolicy"])
    assert '"Deny"' in text and "AdminAuthApi" in text and ROLE in text
    assert "secretsmanager:GetSecretValue" in text and "secretsmanager:PutSecretValue" in text


def _ci_keys(tpl) -> dict:
    return {k: v for k, v in tpl.find_resources("AWS::KMS::Key").items() if k.startswith("CiKey")}


def test_ci_bucket_uses_kms_only_when_requested(tmp_path):
    def ci(stacks):
        tpl = template(stacks["pipeline"])
        bucket = next(
            b
            for k, b in tpl.find_resources("AWS::S3::Bucket").items()
            if k.startswith("Ci") and "Logs" not in k
        )
        rule = bucket["Properties"]["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]
        return tpl, rule["ServerSideEncryptionByDefault"]["SSEAlgorithm"]

    pipeline_on = "pipeline:\n  enabled: true"
    base = [("pipeline:\n  enabled: false", pipeline_on)]
    tpl, algo = ci(synth_app(_dir(tmp_path, "a"), replace=base))
    assert algo == "AES256" and not _ci_keys(tpl)
    kms_on = [*base, ("  ci_bucket_kms: false", "  ci_bucket_kms: true")]
    tpl, algo = ci(synth_app(_dir(tmp_path, "b"), replace=kms_on))
    assert algo == "aws:kms"
    (key,) = _ci_keys(tpl).values()
    assert key["Properties"]["EnableKeyRotation"] is True


def test_synth_runs_the_portal_npm_audit(tmp_path):
    stacks = synth_app(
        tmp_path, replace=[("pipeline:\n  enabled: false", "pipeline:\n  enabled: true")]
    )
    text = json.dumps(template(stacks["pipeline"]).to_json())
    assert "npm audit --omit=dev --audit-level=high" in text


def test_documents_bucket_retention_is_pinned_and_unversioned(stacks):
    buckets = template(stacks["storage"]).find_resources("AWS::S3::Bucket")
    doc = next(b for k, b in buckets.items() if k.startswith("Documents"))["Properties"]
    assert "VersioningConfiguration" not in doc  # no versioning on purpose (T029)
    rules = {r["Id"]: r for r in doc["LifecycleConfiguration"]["Rules"]}
    assert rules["expire-documents"]["ExpirationInDays"] == 30
    assert rules["expire-work"]["ExpirationInDays"] == 7
