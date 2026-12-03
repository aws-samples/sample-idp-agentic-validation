# SPDX-License-Identifier: Apache-2.0
"""HTTP client that only speaks https.

`urllib.request.urlopen` also opens `file:`, `ftp:` and custom schemes. Every outbound call of the
project goes to an https URL (JWKS, presigned S3 URLs, the deployed API), so those calls use this
opener: any other scheme is refused before a connection is made.
"""

from __future__ import annotations

import urllib.request


def _opener() -> urllib.request.OpenerDirector:
    director = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPRedirectHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.UnknownHandler(),  # any other scheme (file:, ftp:, http:) raises URLError
    ):
        director.add_handler(handler)
    return director


def open_https(request: urllib.request.Request, timeout: float):
    """Opens `request` (https only) and returns the response; HTTP errors raise HTTPError."""
    if not request.full_url.lower().startswith("https://"):
        raise ValueError("only https URLs are allowed")
    return _opener().open(request, timeout=timeout)
