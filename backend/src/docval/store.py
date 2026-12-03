# SPDX-License-Identifier: Apache-2.0
"""Persistencia en DynamoDB (tabla `requests`) y S3 (bucket `documents`). La usan las Lambdas
y la API.

Ítems:
  pk=REQ#{requestId}  sk=META          → solicitud (estado, dueño, atributos)
  pk=REQ#{requestId}  sk=DOC#{docId}   → documento (tipo, estado, veredicto de FastGate, resultado)
S3:
  requests/{requestId}/{documentId}.pdf          → el PDF que sube el frontend
  work/{requestId}/{documentId}/fastgate.json    → análisis de FastGate (texto por página)

No se guarda el contenido de los documentos en DynamoDB ni en los logs.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from docval.models import DocumentResult

ID_RE = r"[A-Za-z0-9._-]{1,64}"
UPLOAD_KEY_RE = re.compile(rf"^requests/({ID_RE})/({ID_RE})\.pdf$")

LOG = logging.getLogger(__name__)
SCAN_PAGE_SIZE = 1000  # items read per Scan page
SCAN_MAX_PAGES = 100  # bounds the delete guard (the 90-day TTL bounds the table)


def upload_key(request_id: str, document_id: str) -> str:
    return f"requests/{request_id}/{document_id}.pdf"


def work_key(request_id: str, document_id: str) -> str:
    return f"work/{request_id}/{document_id}/fastgate.json"


def observation_key(request_id: str, document_id: str) -> str:
    return f"work/{request_id}/{document_id}/agent.json"


def parse_upload_key(key: str) -> tuple[str, str] | None:
    m = UPLOAD_KEY_RE.match(key)
    return (m.group(1), m.group(2)) if m else None


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _to_dynamo(value: Any) -> Any:
    """floats → Decimal (DynamoDB no acepta float)."""
    return json.loads(json.dumps(value), parse_float=Decimal)


def _from_dynamo(value: Any) -> Any:
    if isinstance(value, list):
        return [_from_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: _from_dynamo(v) for k, v in value.items()}
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


class StaleUpload(Exception):
    """El veredicto corresponde a una subida anterior (el documento se volvió a subir)."""


class NotRegistered(Exception):
    """Se subió un archivo para un documento que no está registrado en la solicitud."""


class QuotaExceeded(Exception):
    """El cliente superaría su cuota diaria de documentos."""


class RequestConflict(Exception):
    """Estado incompatible. `code` es el código de error del contrato (CONFLICT, ALREADY_SUBMITTED,
    LIMIT_EXCEEDED, NOT_UPLOADED)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


STATS_KEY = {"pk": "STATS", "sk": "PROCESSING"}
REQUEST_STATUSES = ("CREATED", "PROCESSING", "COMPLETED")
STATS_WINDOW = 20  # últimas N solicitudes para el tiempo estimado


def _ccf(exc: ClientError) -> bool:
    code = exc.response["Error"]["Code"]
    if code == "TransactionCanceledException":
        reasons = exc.response.get("CancellationReasons") or []
        return any(r.get("Code") == "ConditionalCheckFailed" for r in reasons)
    return code == "ConditionalCheckFailedException"


@dataclass
class Store:
    table: Any  # boto3.resource("dynamodb").Table(...)
    s3: Any  # boto3.client("s3")
    bucket: str
    ttl_days: int = 90
    # La política del bucket rechaza cualquier PUT que no declare la llave KMS del proyecto
    kms_key_id: str | None = None

    def _ttl(self) -> int:
        return int(time.time()) + self.ttl_days * 86400

    # --- lectura -------------------------------------------------------------------------
    def get_document(self, request_id: str, document_id: str) -> dict | None:
        item = self.table.get_item(Key={"pk": f"REQ#{request_id}", "sk": f"DOC#{document_id}"}).get(
            "Item"
        )
        return _from_dynamo(item) if item else None

    def get_request(self, request_id: str) -> dict | None:
        item = self.table.get_item(Key={"pk": f"REQ#{request_id}", "sk": "META"}).get("Item")
        return _from_dynamo(item) if item else None

    def read_pdf(self, request_id: str, document_id: str) -> bytes:
        obj = self.s3.get_object(Bucket=self.bucket, Key=upload_key(request_id, document_id))
        return obj["Body"].read()

    def delete_oversize_pdf(self, request_id: str, document_id: str, max_bytes: int) -> bool:
        """Borra el PDF subido si sigue excediendo `max_bytes` (una subida más nueva y válida
        sobre la misma clave no se toca). Devuelve True si lo borró."""
        key = upload_key(request_id, document_id)
        try:
            size = int(self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404", "NotFound"):
                return False
            raise
        if size <= max_bytes:
            return False
        self.s3.delete_object(Bucket=self.bucket, Key=key)
        return True

    def read_gate(self, request_id: str, document_id: str) -> dict | None:
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=work_key(request_id, document_id))
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        return json.loads(obj["Body"].read())

    # --- escritura -----------------------------------------------------------------------
    def put_document(
        self, request_id: str, document_id: str, document_type: str, label: str | None = None
    ) -> None:
        """Registra (o reinicia, para "Resubir") un documento en PENDING_UPLOAD."""
        self.table.put_item(
            Item={
                "pk": f"REQ#{request_id}",
                "sk": f"DOC#{document_id}",
                "document_id": document_id,
                "document_type": document_type,
                "label": label,
                "processing_state": "PENDING_UPLOAD",
                "updated_at": now_iso(),
                "ttl": self._ttl(),
            }
        )

    def write_observation(
        self, request_id: str, document_id: str, run: dict, *, object_ts: float
    ) -> None:
        """Lo que observó el agente al subir (se reutiliza al validar después del submit)."""
        self._put_json(
            observation_key(request_id, document_id), {"object_ts": object_ts, "run": run}
        )

    def read_observation(
        self, request_id: str, document_id: str, *, object_ts: float
    ) -> dict | None:
        """La observación, solo si corresponde a la subida vigente (`object_ts`)."""
        try:
            obj = self.s3.get_object(
                Bucket=self.bucket, Key=observation_key(request_id, document_id)
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        data = json.loads(obj["Body"].read())
        if abs(float(data.get("object_ts", -1)) - float(object_ts)) > 1e-6:
            return None  # de una subida anterior
        return data["run"]

    def _put_json(self, key: str, value: dict) -> None:
        sse = (
            {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id}
            if self.kms_key_id
            else {}
        )
        self.s3.put_object(
            Bucket=self.bucket,
            Key=key,
            ContentType="application/json",
            Body=json.dumps(value, ensure_ascii=False).encode("utf-8"),
            **sse,
        )

    def record_screen(
        self, request_id: str, document_id: str, result: DocumentResult, *, object_ts: float
    ) -> None:
        """Rechazo inmediato del cribado al subir. Solo si el documento sigue en UPLOADED, sin
        resultado y con la MISMA subida (si se volvió a subir o ya se envió, no se toca)."""
        try:
            self.table.update_item(
                Key={"pk": f"REQ#{request_id}", "sk": f"DOC#{document_id}"},
                UpdateExpression="SET #r = :result, processing_state = :done, updated_at = :now "
                "REMOVE screen_pending",
                ConditionExpression="processing_state = :uploaded AND attribute_not_exists(#r) "
                "AND object_ts = :ts",
                ExpressionAttributeNames={"#r": "result"},
                ExpressionAttributeValues={
                    ":result": _to_dynamo(result.model_dump(mode="json", by_alias=True)),
                    ":done": "COMPLETED",
                    ":uploaded": "UPLOADED",
                    ":now": now_iso(),
                    ":ts": Decimal(str(object_ts)),
                },
            )
        except ClientError as exc:
            if _ccf(exc):
                raise StaleUpload(f"{request_id}/{document_id}") from exc
            raise

    def finish_screen(self, request_id: str, document_id: str, *, object_ts: float) -> None:
        """El cribado terminó sin rechazo (o se omitió): ya no hay veredicto en vivo pendiente.
        Solo para la misma subida: una más nueva tiene su propio cribado."""
        try:
            self.table.update_item(
                Key={"pk": f"REQ#{request_id}", "sk": f"DOC#{document_id}"},
                UpdateExpression="REMOVE screen_pending SET updated_at = :now",
                ConditionExpression="object_ts = :ts",
                ExpressionAttributeValues={":ts": Decimal(str(object_ts)), ":now": now_iso()},
            )
        except ClientError as exc:
            if not _ccf(exc):
                raise

    def write_gate(self, request_id: str, document_id: str, gate: dict) -> None:
        sse = (
            {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id}
            if self.kms_key_id
            else {}
        )
        self.s3.put_object(
            Bucket=self.bucket,
            Key=work_key(request_id, document_id),
            Body=json.dumps(gate, ensure_ascii=False).encode("utf-8"),
            ContentType="application/json",
            **sse,
        )

    def record_gate(
        self,
        request_id: str,
        document_id: str,
        *,
        object_ts: float,
        summary: dict,
        result: DocumentResult | None,
        screen_pending: bool = False,
    ) -> None:
        """Guarda el veredicto de FastGate. `object_ts` (LastModified del objeto en S3) evita que un
        veredicto de una subida vieja pise el de una más nueva. `screen_pending`: queda pendiente
        el cribado con IA al subir (la API lo expone como `liveCheckPending`)."""
        values: dict[str, Any] = {
            ":gate": _to_dynamo(summary),
            ":ts": Decimal(str(object_ts)),
            ":now": now_iso(),
            ":state": "COMPLETED" if result else "UPLOADED",
        }
        expr = (
            "SET gate = :gate, object_ts = :ts, uploaded_at = :now, updated_at = :now, "
            "processing_state = :state"
        )
        removes = []
        if result is not None:
            expr += ", #r = :result"
            values[":result"] = _to_dynamo(result.model_dump(mode="json", by_alias=True))
        else:
            removes.append("#r")
        if screen_pending and result is None:
            expr += ", screen_pending = :sp"
            values[":sp"] = True
        else:
            removes.append("screen_pending")
        expr += " REMOVE " + ", ".join(removes)
        try:
            self.table.update_item(
                Key={"pk": f"REQ#{request_id}", "sk": f"DOC#{document_id}"},
                UpdateExpression=expr,
                ConditionExpression=(
                    "attribute_exists(pk) AND (attribute_not_exists(object_ts) OR object_ts <= :ts)"
                ),
                ExpressionAttributeNames={"#r": "result"},
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            if self.get_document(request_id, document_id) is None:
                raise NotRegistered(f"{request_id}/{document_id}") from exc
            raise StaleUpload(f"{request_id}/{document_id}") from exc

    def record_result(self, request_id: str, document_id: str, result: DocumentResult) -> None:
        self.table.update_item(
            Key={"pk": f"REQ#{request_id}", "sk": f"DOC#{document_id}"},
            UpdateExpression="SET #r = :result, processing_state = :state, updated_at = :now",
            ConditionExpression="attribute_exists(pk)",
            ExpressionAttributeNames={"#r": "result"},
            ExpressionAttributeValues={
                ":result": _to_dynamo(result.model_dump(mode="json", by_alias=True)),
                ":state": "COMPLETED",
                ":now": now_iso(),
            },
        )

    # --- solicitudes (API y workflow) ----------------------------------------------------
    def query_request(self, request_id: str) -> tuple[dict | None, list[dict]]:
        """(META, documentos en el orden en que se registraron)."""
        items: list[dict] = []
        kwargs: dict[str, Any] = {"KeyConditionExpression": Key("pk").eq(f"REQ#{request_id}")}
        while True:
            resp = self.table.query(**kwargs)
            items += resp.get("Items", [])
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        items = _from_dynamo(items)
        meta = next((i for i in items if i["sk"] == "META"), None)
        docs = [i for i in items if i["sk"].startswith("DOC#")]
        docs.sort(key=lambda d: (d.get("position", 0), d["sk"]))
        return meta, docs

    def has_active_documents(self, document_type: str) -> bool:
        """True while a document of this type is being processed (guards the type delete, T020).

        The table has no index by type, so this scans (filtered) until the first match. After
        SCAN_MAX_PAGES pages it logs a warning and answers False: the admin delete stays available.
        """
        scan: dict[str, Any] = {
            "FilterExpression": Attr("document_type").eq(document_type)
            & Attr("processing_state").eq("PROCESSING"),
            "ProjectionExpression": "pk",
            "Limit": SCAN_PAGE_SIZE,
        }
        for _ in range(SCAN_MAX_PAGES):
            page = self.table.scan(**scan)
            if page.get("Items"):
                return True
            if "LastEvaluatedKey" not in page:
                return False
            scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        LOG.warning("active documents scan hit the page cap; allowing the delete")
        return False

    def consume_quota(self, owner: str, day: str, units: int, limit: int) -> None:
        """Suma `units` al contador diario del dueño. QuotaExceeded si pasaría de `limit`."""
        if units > limit:
            raise QuotaExceeded(owner)
        try:
            self.table.update_item(
                Key={"pk": f"QUOTA#{owner}", "sk": f"DAY#{day}"},
                UpdateExpression="ADD #used :n SET #ttl = :ttl",
                ConditionExpression="attribute_not_exists(#used) OR #used <= :room",
                ExpressionAttributeNames={"#used": "used", "#ttl": "ttl"},
                ExpressionAttributeValues={
                    ":n": units,
                    ":room": limit - units,
                    ":ttl": int(time.time()) + 2 * 86400,
                },
            )
        except ClientError as exc:
            if _ccf(exc):
                raise QuotaExceeded(owner) from exc
            raise

    def refund_quota(self, owner: str, day: str, units: int) -> None:
        """Devuelve `units` al contador diario (falla de la operación que los consumió)."""
        try:
            self.table.update_item(
                Key={"pk": f"QUOTA#{owner}", "sk": f"DAY#{day}"},
                UpdateExpression="ADD #used :neg",
                ConditionExpression="#used >= :n",
                ExpressionAttributeNames={"#used": "used"},
                ExpressionAttributeValues={":neg": -units, ":n": units},
            )
        except ClientError as exc:
            if not _ccf(exc):
                raise

    def create_request(
        self,
        request_id: str,
        *,
        owner: str,
        body_hash: str,
        attributes: dict[str, Any],
        documents: list[dict[str, Any]],
    ) -> bool:
        """Crea META y los documentos. Devuelve True si se creó y False si ya existía con el
        mismo cuerpo y el mismo dueño (reintento idempotente). Si no, RequestConflict."""
        now = now_iso()
        try:
            self.table.put_item(
                Item=_to_dynamo(
                    {
                        "pk": f"REQ#{request_id}",
                        "sk": "META",
                        "request_id": request_id,
                        "owner": owner,
                        "body_hash": body_hash,
                        "status": "CREATED",
                        "created_at": now,
                        "updated_at": now,
                        "ttl": self._ttl(),
                        **attributes,
                    }
                ),
                ConditionExpression="attribute_not_exists(pk)",
            )
            created = True
        except ClientError as exc:
            if not _ccf(exc):
                raise
            meta = self.get_request(request_id) or {}
            if meta.get("owner") != owner or meta.get("body_hash") != body_hash:
                raise RequestConflict("CONFLICT", "existe con otro cuerpo") from exc
            if meta.get("status") != "CREATED":
                raise RequestConflict("ALREADY_SUBMITTED") from exc
            created = False
        for position, d in enumerate(documents):
            try:  # si ya existe (reintento) se conserva su estado
                self.table.put_item(
                    Item=self._document_item(
                        request_id, d["document_id"], d["document_type"], d.get("label"), position
                    ),
                    ConditionExpression="attribute_not_exists(pk)",
                )
            except ClientError as exc:
                if not _ccf(exc):
                    raise
        return created

    def _document_item(
        self,
        request_id: str,
        document_id: str,
        document_type: str,
        label: str | None,
        position: int,
    ) -> dict:
        return {
            "pk": f"REQ#{request_id}",
            "sk": f"DOC#{document_id}",
            "document_id": document_id,
            "document_type": document_type,
            "label": label,
            "processing_state": "PENDING_UPLOAD",
            "position": position,
            "updated_at": now_iso(),
            "ttl": self._ttl(),
        }

    def register_document(
        self,
        request_id: str,
        document_id: str,
        document_type: str,
        label: str | None,
        *,
        max_documents: int,
    ) -> None:
        """Agrega o reinicia ("Resubir") un documento, solo si la solicitud sigue en CREATED."""
        meta, docs = self.query_request(request_id)
        if meta is None:
            raise NotRegistered(request_id)
        existing = next((d for d in docs if d["document_id"] == document_id), None)
        if existing is None and len(docs) >= max_documents:
            raise RequestConflict("LIMIT_EXCEEDED")
        position = existing.get("position", 0) if existing else len(docs)
        item = self._document_item(request_id, document_id, document_type, label, position)
        # El cliente del recurso Table serializa los tipos de Python (no se usa {"S": ...})
        client = self.table.meta.client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "ConditionCheck": {
                            "TableName": self.table.name,
                            "Key": {"pk": f"REQ#{request_id}", "sk": "META"},
                            "ConditionExpression": "#s = :created",
                            "ExpressionAttributeNames": {"#s": "status"},
                            "ExpressionAttributeValues": {":created": "CREATED"},
                        }
                    },
                    {"Put": {"TableName": self.table.name, "Item": _to_dynamo(item)}},
                ]
            )
        except ClientError as exc:
            if _ccf(exc):
                raise RequestConflict("ALREADY_SUBMITTED") from exc
            raise

    def mark_submitted(self, request_id: str, *, estimated_seconds: int) -> None:
        now = now_iso()
        try:
            self.table.update_item(
                Key={"pk": f"REQ#{request_id}", "sk": "META"},
                UpdateExpression="SET #s = :processing, submitted_at = :now, updated_at = :now, "
                "estimated_completion_seconds = :est",
                ConditionExpression="#s = :created",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":processing": "PROCESSING",
                    ":created": "CREATED",
                    ":now": now,
                    ":est": estimated_seconds,
                },
            )
        except ClientError as exc:
            if _ccf(exc):
                raise RequestConflict("ALREADY_SUBMITTED") from exc
            raise

    def revert_submitted(self, request_id: str) -> None:
        """Si no se pudo iniciar el workflow, vuelve a CREATED (se puede reintentar)."""
        self.table.update_item(
            Key={"pk": f"REQ#{request_id}", "sk": "META"},
            UpdateExpression="SET #s = :created, updated_at = :now REMOVE submitted_at",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":created": "CREATED", ":now": now_iso()},
        )

    def update_request(self, request_id: str, **fields: Any) -> None:
        names = {f"#f{i}": k for i, k in enumerate(fields)}
        values = {f":v{i}": v for i, v in enumerate(fields.values())}
        sets = ", ".join(f"#f{i} = :v{i}" for i in range(len(fields)))
        self.table.update_item(
            Key={"pk": f"REQ#{request_id}", "sk": "META"},
            UpdateExpression=f"SET {sets}, updated_at = :now",
            ConditionExpression="attribute_exists(pk)",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues={**_to_dynamo(values), ":now": now_iso()},
        )

    def set_processing(self, request_id: str, document_id: str) -> None:
        self.table.update_item(
            Key={"pk": f"REQ#{request_id}", "sk": f"DOC#{document_id}"},
            UpdateExpression="SET processing_state = :p, updated_at = :now",
            ConditionExpression="attribute_exists(pk)",
            ExpressionAttributeValues={":p": "PROCESSING", ":now": now_iso()},
        )

    def claim_once(self, request_id: str, attribute: str) -> bool:
        """Marca `attribute` con la hora actual solo si no existía (para no repetir un envío)."""
        try:
            self.table.update_item(
                Key={"pk": f"REQ#{request_id}", "sk": "META"},
                UpdateExpression="SET #a = :now",
                ConditionExpression="attribute_exists(pk) AND attribute_not_exists(#a)",
                ExpressionAttributeNames={"#a": attribute},
                ExpressionAttributeValues={":now": now_iso()},
            )
        except ClientError as exc:
            if _ccf(exc):
                return False
            raise
        return True

    def release_claim(self, request_id: str, attribute: str) -> None:
        self.table.update_item(
            Key={"pk": f"REQ#{request_id}", "sk": "META"},
            UpdateExpression="REMOVE #a",
            ExpressionAttributeNames={"#a": attribute},
        )

    # --- tiempo estimado -----------------------------------------------------------------
    def seconds_per_document(self) -> float | None:
        """Promedio de segundos por documento de las últimas solicitudes (None si no hay)."""
        item = self.table.get_item(Key=STATS_KEY).get("Item")
        samples = _from_dynamo(item.get("samples", [])) if item else []
        return sum(samples) / len(samples) if samples else None

    def record_processing_time(self, seconds: float, documents: int) -> None:
        if documents <= 0:
            return
        item = self.table.get_item(Key=STATS_KEY).get("Item")
        samples = _from_dynamo(item.get("samples", [])) if item else []
        samples = [*samples, round(seconds / documents, 2)][-STATS_WINDOW:]
        self.table.put_item(
            Item=_to_dynamo({**STATS_KEY, "samples": samples, "updated_at": now_iso()})
        )
