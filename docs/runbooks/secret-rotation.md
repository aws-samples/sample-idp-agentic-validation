<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runbook: rotar el secreto del cliente de prueba del IdP
Cuándo usarlo: cada 90 días (cadencia sugerida), cuando alguien con acceso al secreto deja el
equipo o cuando la alarma de lectura del secreto (`alerts.secret_read_rule`) avisa de una lectura
inesperada.
El secreto `<prefix>/auth/service-client` (Secrets Manager) guarda el `client_id` y el
`client_secret` del cliente de prueba que el portal usa en «Probar conexión». Pertenece al IdP
externo (Cognito existente o Auth0), por eso no hay una Lambda de rotación automática. El secreto
es de solo escritura: la API nunca lo devuelve.
Pasos:
1. En el IdP, crea un nuevo secreto para el cliente de prueba (o un cliente nuevo). No revoques
   todavía el anterior.
2. En el portal, «Autenticación de la API»: pega el nuevo secreto y guarda
   (`PUT /admin/settings/auth` con `secret`). El secreto queda ligado al host de tokens guardado.
3. Pulsa «Probar conexión» (`POST /admin/settings/auth/test`). Debe responder `ok: true`.
4. Si usas `auth.restrict_secret_access: true`, confirma que el rol `VerifyAuth` del pipeline está
   en `auth.secret_allowed_role_arns`; si no, `make smoke-api` no podrá leer el secreto.
5. Revoca el secreto anterior en el IdP.
6. Anota la fecha de la rotación.
Qué significa la alarma de lectura del secreto: un principal que no está en
`alerts.secret_read_allowed_role_arns` leyó el secreto. Revisa en CloudTrail quién fue; si no lo
reconoces, rota el secreto con estos pasos de inmediato.
