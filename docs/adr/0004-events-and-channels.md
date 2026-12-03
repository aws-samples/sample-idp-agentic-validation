<!-- SPDX-License-Identifier: Apache-2.0 -->
# ADR 0004: Eventos en un bus propio y canales como etiquetas

**Estado:** aceptado

## Contexto

Cada cliente notifica por canales distintos: correo, WhatsApp, SMS, su propia API u otros. Esos
canales cambian con el tiempo, y otras aplicaciones necesitan reaccionar a los resultados.

## Decisión

- **Bus propio:** `<prefix>-idp-events`, con source `docval`. Se publican cinco detail-types:

  | detail-type |
  |---|
  | `idp.document.approved` |
  | `idp.document.rejected` |
  | `idp.document.needs_review` |
  | `idp.request.completed` |
  | `idp.request.failed` |

- **El canal no va en el nombre del evento.** El canal va en `detail.channels`, que se llena con
  la tabla «resultado → canales» del portal (`SETTINGS#notifications`). Los canales son etiquetas
  libres.
- **El sistema no envía nada.** Solo publica en el bus. CDK crea dos tipos de reglas:
  - `idp-audit`: manda todos los eventos a CloudWatch Logs, con un target nativo y sin Lambda;
  - una regla de ejemplo por canal, sin target.
- **El portal no crea reglas.** Muestra el patrón de cada canal listo para copiar.
- **Un solo punto de publicación:** `docval.handlers.common.publish_document` y `publish_request`.
  Los llaman:
  - el rechazo en vivo de FastGate o del cribado;
  - el resultado de cada documento;
  - el cierre de la solicitud.
- **`detail` es un resumen:**
  - los IDs, el resultado, el motivo, el tipo detectado y la certeza;
  - de la extracción, solo el `summary` y las cantidades.

  Nombres, direcciones y valores de campos se quedan en DynamoDB y se consultan con
  `GET /requests/{id}`.

## Consecuencias

- **Agregar un canal no toca el sistema.** Se agrega la etiqueta en el portal y un consumidor con
  su regla en el bus. Hay un ejemplo en `examples/notification-consumer/`.
- **Los eventos no llevan datos personales.** Por eso no aparecen ni en el bus ni en los logs de
  auditoría.
