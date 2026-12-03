# SPDX-License-Identifier: Apache-2.0
"""Service authentication: one OIDC provider (existing Cognito pool or Auth0) set in the portal."""

from docval.auth.config import (
    Auth0Provider,
    ClientSecret,
    CognitoProvider,
    allowed_issuers,
    allowed_token_hosts,
    check_allowed,
    dump_config,
    parse_config,
)
from docval.auth.verify import InvalidToken, Principal, verify_token

__all__ = [
    "Auth0Provider",
    "ClientSecret",
    "CognitoProvider",
    "InvalidToken",
    "Principal",
    "allowed_issuers",
    "allowed_token_hosts",
    "check_allowed",
    "dump_config",
    "parse_config",
    "verify_token",
]
