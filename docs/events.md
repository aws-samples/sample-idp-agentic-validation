<!-- SPDX-License-Identifier: Apache-2.0 -->
# Eventos de doc-validator

- **Bus:** `<prefix>-idp-events`, una salida del stack `<prefix>-events`.
- **Source:** `docval`.
- **Dónde se publican:** en `backend/src/docval/handlers/common.py`, funciones `publish_document` y
  `publish_request`. Es el único punto de publicación.

## Detail-types

| detail-type | Cuándo |
|---|---|
| `idp.document.approved` | El documento es válido (`VALID`) |
| `idp.document.rejected` | Sin contenido, tipo incorrecto o ilegible. Con `live=true` es el rechazo inmediato después de la subida |
| `idp.document.needs_review` | La certeza es baja o falló el procesamiento: lo revisa una persona |
| `idp.request.completed` | Todos los documentos de la solicitud tienen resultado |
| `idp.request.failed` | El workflow falló: los documentos sin resultado pasaron a revisión |

## `detail` de un documento

```json
{
  "requestId": "SOL-1",
  "documentId": "DOC-01",
  "documentType": "AUDIT_REPORT",
  "outcome": "REJECTED",
  "status": "INVALID_NO_CONTENT",
  "reason": "BLANK_PAGE",
  "decidedBy": "FAST_GATE",
  "live": true,
  "detectedType": null,
  "typeConfidence": null,
  "extraction": null,
  "channels": ["whatsapp", "ses"],
  "occurredAt": "2026-11-26T10:00:00+00:00"
}
```

Cuando el documento pasó por el agente, `extraction` trae el resumen y las cantidades:
`{"summary": "...", "counts": {"subjects": 2, "addresses": 1, ...}}`.

**El evento no lleva nombres, direcciones ni valores de campos.** Para obtenerlos, llama a
`GET /requests/{requestId}` con un token de tu IdP de servicio.

## `detail` de una solicitud

```json
{
  "requestId": "SOL-1",
  "status": "COMPLETED",
  "summary": { "total": 3, "approved": 2, "rejected": 1, "needsReview": 0, "pending": 0 },
  "channels": ["api"],
  "occurredAt": "2026-11-26T10:05:00+00:00"
}
```

## Canales

Los canales son etiquetas que se definen en el portal, en «Notificaciones». En la misma pantalla se
asigna qué canales recibe cada evento: aprobado, rechazado, en revisión, solicitud completada y
solicitud con errores.

El sistema no envía nada por los canales. Para conectar uno:

1. Crea una regla en el bus con el patrón del canal. El portal lo muestra listo para copiar:

   ```json
   { "source": ["docval"], "detail": { "channels": ["whatsapp"] } }
   ```

2. Ponle a la regla un target que haga el envío. Puede ser una Lambda, una API destination de
   EventBridge o una cola.

Hay un ejemplo completo en `examples/notification-consumer/`. Se despliega con
`examples.enabled: true`.

## Reglas que crea CDK

- **`<prefix>-idp-audit`:** manda todos los eventos al log group
  `/aws/events/<prefix>-idp-audit`.
- **`<prefix>-idp-notifications-<canal>`:** una regla de ejemplo por cada canal de
  `events.example_channels`, sin target.
## Quién puede publicar y crear reglas
- **Publicar:** con `events.restrict_publishers: true` (por defecto), una política del bus deniega
  `events:PutEvents` a todo principal que no sea uno de los roles de procesamiento de doc-validator.
  Para permitir a otro publicador, agrega su rol a `events.publisher_role_arns`.
- **Crear reglas y targets:** lo controla el IAM de la cuenta (`events:PutRule`, `events:PutTargets`
  sobre el bus `<prefix>-idp-events`). El proyecto no lo restringe: quien administra la cuenta decide
  quién puede conectar un consumidor. Cada consumidor recibe los mismos eventos y es responsable de
  lo que haga con ellos.
- **Auditoría:** `<prefix>-idp-audit` guarda todos los eventos en un log group cifrado con KMS.
- **Alertas:** con `alerts.enabled` hay una alarma sobre `PutEventsApproximateFailedCount`, que también
  cuenta las llamadas denegadas por la política. Ver el [README](../README.md).
