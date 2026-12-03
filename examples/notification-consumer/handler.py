# SPDX-License-Identifier: Apache-2.0
"""EXAMPLE consumer of the `idp-events` bus. It is NOT part of the product.

It is subscribed with a rule like:
    {"source": ["docval"], "detail": {"channels": ["whatsapp"]}}
and receives the doc-validator events whose outcome is routed to that channel in the portal.

The event `detail` is a summary (ids, outcome, reason, detected type, confidence, extraction
summary and counts). If you need the names, addresses or fields, call
GET /requests/{requestId} with a token of your service IdP.
"""

from __future__ import annotations

import json
import logging

LOG = logging.getLogger()
LOG.setLevel(logging.INFO)

TEMPLATES = {
    "idp.document.approved": "El documento {documentId} fue aprobado.",
    "idp.document.rejected": "El documento {documentId} fue rechazado ({reason}).",
    "idp.document.needs_review": "El documento {documentId} requiere revisión.",
    "idp.request.completed": "La solicitud {requestId} terminó: {summary}.",
    "idp.request.failed": "La solicitud {requestId} terminó con errores; se revisará.",
}


def render(detail_type: str, detail: dict) -> str:
    template = TEMPLATES.get(detail_type, "{requestId}")
    return template.format_map(
        {k: detail.get(k, "") for k in ("documentId", "requestId", "reason", "summary")}
    )


def handler(event: dict, _context=None) -> dict:
    detail_type, detail = event.get("detail-type", ""), event.get("detail") or {}
    message = render(detail_type, detail)
    for channel in detail.get("channels", []):
        # TODO: enviar por tu canal. Ejemplos:
        #   ses      → boto3.client("sesv2").send_email(...)
        #   sms      → boto3.client("pinpoint-sms-voice-v2").send_text_message(...)
        #   whatsapp → boto3.client("socialmessaging").send_whatsapp_message(...)
        #   api      → a POST to your system (or use an EventBridge API destination instead)
        LOG.info(
            json.dumps(
                {
                    "channel": channel,
                    "type": detail_type,
                    "requestId": detail.get("requestId"),
                    "message": message,
                }
            )
        )
    return {"delivered": len(detail.get("channels", []))}
