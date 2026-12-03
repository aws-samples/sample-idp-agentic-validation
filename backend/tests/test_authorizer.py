# SPDX-License-Identifier: Apache-2.0
"""OIDC authorizer with RSA keys generated in the test (no real IdP)."""

from __future__ import annotations

import base64
import json
import os
import secrets
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import ValidationError

from docval.auth import (
    Auth0Provider,
    CognitoProvider,
    InvalidToken,
    authorizer,
    dump_config,
    parse_config,
    verify_token,
)

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
HS_KEY = secrets.token_bytes(32)  # random symmetric key for the forged-token (HS256) tests


def unsigned_token(claims: dict, kid: str) -> str:
    """A JWT with alg=none and an empty signature, built by hand to prove it is rejected."""

    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none', 'typ': 'JWT', 'kid': kid})}.{part(claims)}."


OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
COGNITO = CognitoProvider(
    user_pool_id="us-east-1_AbC123",
    allowed_client_ids=["client1"],
    required_scope="docval/validate",
)
AUTH0 = Auth0Provider(
    domain="tenant.us.auth0.com",
    audience="https://api.docval.test",
    required_scope="validate:documents",
)
METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/v1/GET/document-types"


def token(claims: dict, key=KEY) -> str:
    now = int(time.time())
    return jwt.encode({"iat": now, "exp": now + 300, **claims}, key, algorithm="RS256")


def cognito_claims(**kw) -> dict:
    return {
        "iss": COGNITO.issuer,
        "sub": "client1",
        "client_id": "client1",
        "token_use": "access",
        "scope": "docval/validate",
        **kw,
    }


def auth0_claims(**kw) -> dict:
    return {
        "iss": AUTH0.issuer,
        "sub": "abc@clients",
        "azp": "abc",
        "aud": AUTH0.audience,
        "scope": "validate:documents",
        **kw,
    }


def key_for(_token):
    return KEY.public_key()


def test_cognito_allowed_client():
    p = verify_token(token(cognito_claims()), COGNITO, key_for)
    assert (p.client_id, p.sub) == ("client1", "client1")


@pytest.mark.parametrize(
    "claims",
    [
        cognito_claims(client_id="intruder"),
        cognito_claims(scope="other/scope"),
        cognito_claims(token_use="id"),  # nosec B106
        cognito_claims(iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_Other"),
        cognito_claims(exp=int(time.time()) - 3600),
    ],
)
def test_cognito_rejections(claims):
    with pytest.raises(InvalidToken):
        verify_token(token(claims), COGNITO, key_for)


def test_auth0_audience_and_permissions():
    assert verify_token(token(auth0_claims()), AUTH0, key_for).client_id == "abc"
    rbac = auth0_claims(scope="", permissions=["validate:documents"])
    assert verify_token(token(rbac), AUTH0, key_for).client_id == "abc"
    with pytest.raises(InvalidToken):
        verify_token(token(auth0_claims(aud="https://other.api")), AUTH0, key_for)


def test_wrong_signature_and_algorithm():
    with pytest.raises(InvalidToken):
        verify_token(token(auth0_claims(), OTHER_KEY), AUTH0, key_for)
    hs = jwt.encode(
        auth0_claims(exp=int(time.time()) + 60, iat=int(time.time())), HS_KEY, algorithm="HS256"
    )
    with pytest.raises(InvalidToken):
        verify_token(hs, AUTH0, key_for)


def test_config_parsing_and_hosts():
    cfg = parse_config(
        '{"provider": "auth0", "domain": "Tenant.us.auth0.com", '
        '"audience": "x", "requiredScope": "a:b"}'
    )
    assert isinstance(cfg, Auth0Provider) and cfg.issuer == "https://tenant.us.auth0.com/"
    for bad in ("127.0.0.1", "localhost", "metadata.localhost", "not a host"):
        with pytest.raises(ValidationError):
            Auth0Provider(domain=bad, audience="x", required_scope="a")
    assert COGNITO.jwks_url.endswith("us-east-1_AbC123/.well-known/jwks.json")


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("AUTH_CONFIG_PARAMETER", "/docval/test/auth/service")
    authorizer._cache.update(at=time.monotonic(), config=AUTH0)
    yield
    authorizer._cache.update(at=0.0, config=None)


def test_handler_allows_with_context(configured):
    event = {"authorizationToken": f"Bearer {token(auth0_claims())}", "methodArn": METHOD_ARN}
    out = authorizer.handler(event, signing_key_for=key_for)
    statement = out["policyDocument"]["Statement"][0]
    assert (statement["Effect"], statement["Resource"]) == (
        "Allow",
        "arn:aws:execute-api:us-east-1:123456789012:abc123/v1/*/*",
    )
    assert out["context"]["clientId"] == "abc"


@pytest.mark.parametrize("header", ["", "Basic abc", "Bearer ", "Bearer not-a-jwt"])
def test_handler_rejects_bad_tokens(configured, header):
    with pytest.raises(Exception, match="Unauthorized"):
        authorizer.handler(
            {"authorizationToken": header, "methodArn": METHOD_ARN}, signing_key_for=key_for
        )


def test_handler_without_config_is_fail_closed(monkeypatch):
    monkeypatch.setenv("AUTH_CONFIG_PARAMETER", "/docval/test/auth/service")
    authorizer._cache.update(at=0.0, config=None)

    class NoParam:
        def get_parameter(self, Name):
            raise RuntimeError("ParameterNotFound")

    assert authorizer.load_config(NoParam()) is None
    monkeypatch.setattr(authorizer, "load_config", lambda: None)
    event = {"authorizationToken": f"Bearer {token(auth0_claims())}", "methodArn": METHOD_ARN}
    with pytest.raises(Exception, match="Unauthorized"):
        authorizer.handler(event, signing_key_for=key_for)


def test_auth0_client_allowlist_is_optional():
    restricted = AUTH0.model_copy(update={"allowed_client_ids": ["abc"]})
    assert verify_token(token(auth0_claims()), restricted, key_for).client_id == "abc"
    with pytest.raises(InvalidToken, match="client not allowed"):
        verify_token(token(auth0_claims(azp="intruder")), restricted, key_for)
    # no allowlist: today's behavior (any application of the tenant)
    assert verify_token(token(auth0_claims(azp="intruder")), AUTH0, key_for).client_id == "intruder"
    parsed = parse_config({**AUTH0.model_dump(by_alias=True), "allowedClientIds": ["abc"]})
    assert parsed.allowed_client_ids == ["abc"]
    with pytest.raises(ValidationError):
        parse_config({**AUTH0.model_dump(by_alias=True), "allowedClientIds": []})


class _Ssm:
    def __init__(self, config):
        self.config = config

    def get_parameter(self, Name):
        return {"Parameter": {"Value": dump_config(self.config)}}


def test_issuer_outside_the_allowlist_is_unauthorized(monkeypatch):
    monkeypatch.setenv("AUTH_CONFIG_PARAMETER", "/docval/test/auth/service")
    monkeypatch.setenv("AUTH_ALLOWED_ISSUERS", json.dumps([COGNITO.issuer]))
    authorizer._cache.update(at=0.0, config=None)
    assert authorizer.load_config(_Ssm(AUTH0)) is None  # SSM written by other means
    assert authorizer.load_config(_Ssm(COGNITO)) == COGNITO
    authorizer._cache.update(at=0.0, config=None)


def test_no_allowlist_keeps_any_valid_issuer(monkeypatch):
    monkeypatch.setenv("AUTH_CONFIG_PARAMETER", "/docval/test/auth/service")
    monkeypatch.delenv("AUTH_ALLOWED_ISSUERS", raising=False)
    authorizer._cache.update(at=0.0, config=None)
    assert authorizer.load_config(_Ssm(AUTH0)) == AUTH0
    authorizer._cache.update(at=0.0, config=None)


@pytest.mark.aws
def test_real_auth0_token():
    """Optional: AUTH0_DOMAIN, AUTH0_AUDIENCE, AUTH0_SCOPE, AUTH0_CLIENT_ID, AUTH0_CLIENT_SECRET."""
    import json
    import urllib.request

    from docval.httpsonly import open_https

    names = (
        "AUTH0_DOMAIN",
        "AUTH0_AUDIENCE",
        "AUTH0_SCOPE",
        "AUTH0_CLIENT_ID",
        "AUTH0_CLIENT_SECRET",
    )
    if not all(os.environ.get(n) for n in names):
        pytest.skip("Auth0 test credentials not set")
    cfg = Auth0Provider(
        domain=os.environ["AUTH0_DOMAIN"],
        audience=os.environ["AUTH0_AUDIENCE"],
        required_scope=os.environ["AUTH0_SCOPE"],
    )
    body = json.dumps(
        {
            "client_id": os.environ["AUTH0_CLIENT_ID"],
            "client_secret": os.environ["AUTH0_CLIENT_SECRET"],
            "audience": cfg.audience,
            "grant_type": "client_credentials",
        }
    ).encode()
    req = urllib.request.Request(cfg.token_url, body, {"Content-Type": "application/json"})  # noqa: S310
    with open_https(req, timeout=10) as resp:
        access = json.loads(resp.read())["access_token"]
    assert verify_token(access, cfg).client_id


# --- JWKS cache (T026) and header rejections (T001) ---------------------------------------------
class FakeIdp:
    """Counts JWKS fetches; `down` simulates an outage; `clock.now` is the fake time."""

    def __init__(self, kids=("k1",)):
        self.fetches, self.down, self.now, self.kids = 0, False, 1000.0, list(kids)

    def clock(self) -> float:
        return self.now

    def fetch(self, url: str) -> dict:
        self.fetches += 1
        if self.down:
            raise OSError("idp down")
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
        return {"keys": [{**jwk, "kid": k, "use": "sig", "alg": "RS256"} for k in self.kids]}


@pytest.fixture
def idp(monkeypatch):
    from docval.auth import verify

    fake = FakeIdp()
    monkeypatch.setattr(verify, "JWKS", verify.JwksCache(fake.fetch, fake.clock))
    return fake


def kid_token(kid="k1", claims=None, key=KEY, **headers):
    now = int(time.time())
    payload = {"iat": now, "exp": now + 300, **(claims or auth0_claims())}
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid, **headers})


def test_known_kid_costs_one_fetch_within_the_ttl(idp):
    for _ in range(5):
        assert verify_token(kid_token(), AUTH0).client_id == "abc"
    assert idp.fetches == 1


def test_100_unknown_kid_tokens_cause_one_fetch(idp):
    for _ in range(100):
        with pytest.raises(InvalidToken):
            verify_token(kid_token("nope"), AUTH0)
    assert idp.fetches == 1
    idp.now += 301  # window over: a rotated key is picked up with one more fetch
    idp.kids = ["k1", "nope"]
    assert verify_token(kid_token("nope"), AUTH0).client_id == "abc"
    assert idp.fetches == 2


def test_warm_cache_survives_an_idp_outage_for_24_hours(idp):
    verify_token(kid_token(), AUTH0)
    idp.down, idp.now = True, idp.now + 3601
    assert verify_token(kid_token(), AUTH0).client_id == "abc"
    idp.now += 3600 * 20  # still under 24 h since the last good fetch
    assert verify_token(kid_token(), AUTH0).client_id == "abc"
    assert idp.fetches == 3  # the failed refreshes are throttled to one per 5 minutes


def test_stale_cache_older_than_24_hours_is_denied(idp):
    verify_token(kid_token(), AUTH0)
    idp.down, idp.now = True, idp.now + 86400 + 1
    with pytest.raises(InvalidToken):
        verify_token(kid_token(), AUTH0)


def test_cold_cache_with_an_outage_fails_closed(idp):
    idp.down = True
    with pytest.raises(InvalidToken):
        verify_token(kid_token(), AUTH0)


def test_handler_denies_when_the_idp_is_down_and_cache_is_cold(idp, configured):
    idp.down = True
    event = {"authorizationToken": f"Bearer {kid_token()}", "methodArn": METHOD_ARN}
    with pytest.raises(Exception, match="Unauthorized"):
        authorizer.handler(event)


def test_alg_none_is_rejected(idp):
    now = int(time.time())
    unsigned = unsigned_token({"iat": now, "exp": now + 300, **auth0_claims()}, kid="k1")
    with pytest.raises(InvalidToken):
        verify_token(unsigned, AUTH0)
    assert idp.fetches == 0


def test_token_without_kid_is_rejected(idp):
    now = int(time.time())
    no_kid = jwt.encode({"iat": now, "exp": now + 300, **auth0_claims()}, KEY, algorithm="RS256")
    with pytest.raises(InvalidToken):
        verify_token(no_kid, AUTH0)
    assert idp.fetches == 0


def test_hs256_signed_with_the_public_key_is_rejected(idp):
    from cryptography.hazmat.primitives import serialization

    public_pem = KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    now = int(time.time())
    forged = jwt.encode(
        {"iat": now, "exp": now + 300, **auth0_claims()},
        HS_KEY,
        algorithm="HS256",
        headers={"kid": "k1"},
    )
    assert forged
    with pytest.raises(InvalidToken):
        verify_token(forged, AUTH0)
    # same attack through an injected key: algorithms=["RS256"] still refuses it
    with pytest.raises(InvalidToken):
        verify_token(forged, AUTH0, lambda _t: public_pem)


def test_https_only_opener_refuses_other_schemes(tmp_path):
    import urllib.request

    from docval.httpsonly import open_https

    local = tmp_path / "x.json"
    local.write_text("{}")
    for url in (f"file://{local}", "http://example.com/jwks.json", "ftp://example.com/x"):
        with pytest.raises(ValueError, match="https"):
            open_https(urllib.request.Request(url), timeout=1)  # noqa: S310
