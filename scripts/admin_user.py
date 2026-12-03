# SPDX-License-Identifier: Apache-2.0
"""Creates (or confirms) the administrator of the portal. Cognito emails a temporary password.

    ADMIN_EMAIL=admin@example.com uv run --all-packages python scripts/admin_user.py dev

The email comes ONLY from the ADMIN_EMAIL environment variable (it is never versioned). Without
it, or with an invalid value, the script fails. `make deploy` runs it after deploying.
"""

from __future__ import annotations

import os
import re
import sys

from stack_outputs import outputs, session_for

from docval_infra.config import load_config

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


class MissingAdminEmail(SystemExit):
    pass


def admin_email() -> str:
    email = os.environ.get("ADMIN_EMAIL", "").strip()
    if not email:
        raise MissingAdminEmail("ERROR: set ADMIN_EMAIL (e.g. ADMIN_EMAIL=admin@example.com)")
    if not EMAIL_RE.match(email):
        raise MissingAdminEmail(f"ERROR: ADMIN_EMAIL is not a valid email: {email!r}")
    return email


def main(argv: list[str]) -> int:
    email = admin_email()
    cfg = load_config(argv[0] if argv else "dev")
    session = session_for(cfg)
    pool = outputs(session, cfg.resource_name("api"))["UserPoolId"]
    idp = session.client("cognito-idp")
    try:
        idp.admin_create_user(
            UserPoolId=pool,
            Username=email,
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "email_verified", "Value": "true"},
            ],
            DesiredDeliveryMediums=["EMAIL"],
        )
        print(f"OK {email} created: Cognito sends the temporary password by email")
    except idp.exceptions.UsernameExistsException:
        print(f"OK {email} already exists")
    idp.admin_add_user_to_group(UserPoolId=pool, Username=email, GroupName=cfg.admin.group)
    print(f"OK {email} is in the group {cfg.admin.group}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
