# SPDX-License-Identifier: Apache-2.0
import pytest

from docval_infra.config import (
    CONFIG_DIR,
    ConfigError,
    assert_account,
    issuer_allowlist_finding,
    load_config,
)


def write(tmp_path, text: str):
    (tmp_path / "t.yaml").write_text(text)
    return tmp_path


def test_example_is_valid():
    cfg = load_config("example", CONFIG_DIR)
    assert cfg.prefix == "docval-dev" and cfg.event_bus_name == "docval-dev-idp-events"
    assert cfg.auth_parameter == "/docval-dev/auth/service"
    assert cfg.all_tags["Project"] == "doc-validator"


@pytest.mark.parametrize(
    ("name", "message"),
    [
        (None, "Missing environment"),
        ("Bad_Name", "Invalid environment"),
        ("nope", "does not exist"),
    ],
)
def test_bad_names(tmp_path, name, message):
    with pytest.raises(ConfigError, match=message):
        load_config(name, tmp_path)


def test_validation_errors(tmp_path):
    base = (CONFIG_DIR / "example.yaml").read_text()
    for old, new in [
        ('account: "123456789012"', 'account: "12"'),
        ("    - https://portal.example.com", '    - "*"'),
        ("    - https://portal.example.com", "    - http://portal.example.com"),
        ("example_channels: [ses, whatsapp, sms, api]", "example_channels: [WhatsApp!]"),
    ]:
        write(tmp_path, base.replace(old, new))
        with pytest.raises(ConfigError, match="invalid configuration"):
            load_config("t", tmp_path)


def test_account_guard():
    cfg = load_config("example", CONFIG_DIR)
    assert_account(cfg, "123456789012")
    with pytest.raises(ConfigError, match="Aborting"):
        assert_account(cfg, "999999999999")


def test_auth_allowlist_is_validated(tmp_path):
    base = (CONFIG_DIR / "example.yaml").read_text()
    ok = "  allowed_issuers: [https://tenant.example.auth0.com/]"
    write(tmp_path, base.replace("  allowed_issuers: []", ok, 1))
    assert load_config("t", tmp_path).auth.allowed_issuers == ["https://tenant.example.auth0.com/"]
    for old, new in [
        ("  allowed_issuers: []", "  allowed_issuers: [http://tenant.example.auth0.com/]"),
        ("  allowed_issuers: []", '  allowed_issuers: ["https://*.example.com/"]'),
        ("  allowed_token_hosts: []", '  allowed_token_hosts: ["*.example.com"]'),
        ("  allowed_token_hosts: []", "  allowed_token_hosts: [https://login.example.com]"),
    ]:
        write(tmp_path, base.replace(old, new, 1))
        with pytest.raises(ConfigError, match="invalid configuration"):
            load_config("t", tmp_path)


def test_empty_issuer_allowlist_warns_in_dev_and_fails_elsewhere(tmp_path):
    base = (CONFIG_DIR / "example.yaml").read_text()
    for env, level in [("dev", "WARN"), ("prod", "FAIL"), ("client-a", "FAIL")]:
        (tmp_path / f"{env}.yaml").write_text(base)
        finding = issuer_allowlist_finding(load_config(env, tmp_path))
        assert finding and finding[0] == level and f"{env}.yaml" in finding[1]
    ok = base.replace(
        "  allowed_issuers: []", "  allowed_issuers: [https://tenant.example.auth0.com/]", 1
    )
    (tmp_path / "prod.yaml").write_text(ok)
    assert issuer_allowlist_finding(load_config("prod", tmp_path)) is None


def test_fastgate_reserved_concurrency_bounds(tmp_path):
    base = (CONFIG_DIR / "example.yaml").read_text()
    assert load_config("example", CONFIG_DIR).processing.fastgate_reserved_concurrency is None
    line = "  default_seconds_per_document: 20"
    for ok, val in (("10", 10),):
        write(tmp_path, base.replace(line, f"{line}\n  fastgate_reserved_concurrency: {ok}"))
        assert load_config("t", tmp_path).processing.fastgate_reserved_concurrency == val
    for bad in ("0", "1001"):
        write(tmp_path, base.replace(line, f"{line}\n  fastgate_reserved_concurrency: {bad}"))
        with pytest.raises(ConfigError, match="invalid configuration"):
            load_config("t", tmp_path)


def test_daily_quota_default_and_bounds(tmp_path):
    base = (CONFIG_DIR / "example.yaml").read_text()
    line = "  max_documents_per_client_per_day: 1000"
    assert line in base
    assert load_config("example", CONFIG_DIR).processing.max_documents_per_client_per_day == 1000
    for ok, val in (("0", 0), ("null", None), ("50", 50)):
        write(tmp_path, base.replace(line, f"  max_documents_per_client_per_day: {ok}"))
        assert load_config("t", tmp_path).processing.max_documents_per_client_per_day == val
    write(tmp_path, base.replace(line, "  max_documents_per_client_per_day: -1"))
    with pytest.raises(ConfigError, match="invalid configuration"):
        load_config("t", tmp_path)


def test_upload_limit_defaults_and_bounds(tmp_path):
    cfg = load_config("example", CONFIG_DIR)
    assert cfg.storage.max_upload_bytes == 104857600
    assert cfg.fastgate_runtime.max_file_mb == 100
    base = (CONFIG_DIR / "example.yaml").read_text()
    line = "  max_upload_bytes: 104857600"
    assert line in base
    write(tmp_path, base.replace(line, "  max_upload_bytes: 5242880"))
    assert load_config("t", tmp_path).fastgate_runtime.max_file_mb == 5
    for bad in ("104857601", "1048575"):
        write(tmp_path, base.replace(line, f"  max_upload_bytes: {bad}"))
        with pytest.raises(ConfigError, match="invalid configuration"):
            load_config("t", tmp_path)


def test_authorizer_reserved_concurrency_bounds(tmp_path):
    base = (CONFIG_DIR / "example.yaml").read_text()
    assert load_config("example", CONFIG_DIR).api.authorizer_reserved_concurrency is None
    line = "  throttle_burst: 20"
    write(tmp_path, base.replace(line, f"{line}\n  authorizer_reserved_concurrency: 10"))
    assert load_config("t", tmp_path).api.authorizer_reserved_concurrency == 10
    for bad in ("0", "1001"):
        write(tmp_path, base.replace(line, f"{line}\n  authorizer_reserved_concurrency: {bad}"))
        with pytest.raises(ConfigError, match="invalid configuration"):
            load_config("t", tmp_path)


def test_permission_boundary_is_off_by_default():
    assert load_config("example", CONFIG_DIR).iam.permission_boundary is False


def test_work_retention_default_and_bounds(tmp_path):
    cfg = load_config("example", CONFIG_DIR)
    assert cfg.storage.effective_work_retention_days == 7
    base = (CONFIG_DIR / "example.yaml").read_text()
    short = base.replace("  retention_days: 30 ", "  retention_days: 3 ")
    write(tmp_path, short)
    assert load_config("t", tmp_path).storage.effective_work_retention_days == 3
    too_long = base.replace("  # work_retention_days: 7", "  work_retention_days: 31")
    write(tmp_path, too_long)
    with pytest.raises(ConfigError, match="work_retention_days"):
        load_config("t", tmp_path)


def test_publisher_role_arns_are_validated(tmp_path):
    cfg = load_config("example", CONFIG_DIR)
    assert cfg.events.restrict_publishers and cfg.events.publisher_role_arns == []
    base = (CONFIG_DIR / "example.yaml").read_text()
    ok = "arn:aws:iam::123456789012:role/my-publisher"
    write(tmp_path, base.replace("publisher_role_arns: []", f"publisher_role_arns: [{ok}]"))
    assert load_config("t", tmp_path).events.publisher_role_arns == [ok]
    write(tmp_path, base.replace("publisher_role_arns: []", "publisher_role_arns: [not-an-arn]"))
    with pytest.raises(ConfigError, match="publisher_role_arns"):
        load_config("t", tmp_path)


def test_alerts_defaults_are_inert_and_validated(tmp_path):
    cfg = load_config("example", CONFIG_DIR)
    assert not cfg.alerts.enabled and not cfg.cloudtrail.create
    assert cfg.alerts.monthly_budget_usd is None
    base = (CONFIG_DIR / "example.yaml").read_text()
    topic = "arn:aws:sns:us-east-1:123456789012:my-topic"
    cases = {
        "mutually exclusive": f"  email: ops@example.com\n  topic_arn: {topic}\n",
        "needs alerts.email": "  monthly_budget_usd: 50\n",
        "topic_arn": "  topic_arn: not-an-arn\n",
        "email": "  email: not-an-email\n",
    }
    for message, lines in cases.items():
        write(tmp_path, base.replace("alerts:  ", "alerts:\n" + lines + "#", 1))
        with pytest.raises(ConfigError, match=message):
            load_config("t", tmp_path)
    write(
        tmp_path,
        base.replace(
            "alerts:  ", "alerts:\n  email: ops@example.com\n  monthly_budget_usd: 50\n#", 1
        ),
    )
    assert load_config("t", tmp_path).alerts.monthly_budget_usd == 50


def test_batch4_options_default_to_todays_behavior():
    cfg = load_config("example", CONFIG_DIR)
    assert cfg.portal.enabled and cfg.portal.writer_role_arns == [] and cfg.portal.api_host is None
    assert cfg.pipeline.ci_bucket_kms is False
    assert cfg.auth.restrict_secret_access is False and cfg.auth.secret_allowed_role_arns == []
    assert cfg.admin.mfa == "optional"  # MFA stays a README recommendation
    assert cfg.storage.retention_days == 30 and cfg.storage.record_ttl_days == 90
    assert cfg.storage.effective_work_retention_days == 7
    assert cfg.portal_bucket == f"{cfg.prefix}-portal-{cfg.account}"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("  writer_role_arns: []", "  writer_role_arns: [not-an-arn]"),
        ("  writer_role_arns: []", "  writer_role_arns: [arn:aws:iam::123:role/x]"),
        (
            "  # api_host: abc123.execute-api.us-east-1.amazonaws.com",
            "  api_host: '*.evil.example'",
        ),
        ("  secret_allowed_role_arns: []", "  secret_allowed_role_arns: [nope]"),
    ],
)
def test_batch4_options_are_validated(tmp_path, old, new):
    text = (CONFIG_DIR / "example.yaml").read_text()
    assert old in text
    with pytest.raises(ConfigError):
        load_config("t", write(tmp_path, text.replace(old, new, 1)))
