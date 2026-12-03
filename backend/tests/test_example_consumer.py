# SPDX-License-Identifier: Apache-2.0
import importlib.util
from pathlib import Path

PATH = Path(__file__).parents[2] / "examples" / "notification-consumer" / "handler.py"
spec = importlib.util.spec_from_file_location("example_consumer", PATH)
consumer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(consumer)


def test_consumer_renders_and_delivers_per_channel(caplog):
    event = {
        "detail-type": "idp.document.rejected",
        "detail": {
            "requestId": "R1",
            "documentId": "D1",
            "reason": "BLANK_PAGE",
            "channels": ["whatsapp"],
        },
    }
    assert consumer.handler(event) == {"delivered": 1}
    assert consumer.render("idp.document.rejected", event["detail"]) == (
        "El documento D1 fue rechazado (BLANK_PAGE)."
    )
