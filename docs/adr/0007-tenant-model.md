<!-- SPDX-License-Identifier: Apache-2.0 -->
# ADR 0007: Modelo de tenant de la API de servicio

**Estado:** aceptado

## Decisión

- **Un client id es un tenant.** El dueño de una solicitud es `app:<clientId>` (o `sub`), tomado
  del autorizador OIDC. No hay vínculo con el usuario final de esa aplicación.
- **Aislamiento.** `GET`, `PUT .../documents/{id}`, `GET .../documents/{id}` y `POST .../submit`
  sobre una solicitud ajena responden 404 y no revelan datos. Los tests lo cubren
  (`backend/tests/test_api.py`).
- **Los ids de solicitud los elige el cliente.** Usa UUIDv4 u otro id imposible de adivinar.
- **Se acepta el 409 en `PUT /requests/{id}` ajeno.** Indica que el id existe, pero no muestra su
  contenido. Incluir al dueño en la clave rompería los datos y las claves de S3 existentes.
- **Fuera de alcance:** vincular la solicitud al usuario final de la aplicación cliente. Si una
  aplicación sirve a varios usuarios, debe aplicar esa separación por su cuenta.
- **Concurrencia.** `POST /requests/{id}/submit` usa una transición condicional de DynamoDB
  (`CREATED` a `PROCESSING`). Con dos envíos en paralelo uno recibe 202 y el otro 409.

## Consecuencias

- Amenazas T003 y T011 (modelo de amenazas): el 409 queda como riesgo residual aceptado.
