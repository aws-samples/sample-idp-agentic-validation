<!-- SPDX-License-Identifier: Apache-2.0 -->
# ADR 0002: Autorizador OIDC configurable para la API de servicio

**Estado:** aceptado

## Contexto

Los sistemas externos llaman a la API con el proveedor de identidad (IdP) que elija quien
despliega: un user pool de Cognito que ya existe o Auth0. El cambio de proveedor se hace desde el
portal admin, sin redesplegar. Los administradores del portal se autentican aparte, con un
Cognito propio que crea el stack.

## Decisión

- **Rutas de servicio** (`/document-types` y `/requests/...`): las protege un Lambda authorizer
  de tipo TOKEN, `docval.auth.authorizer`.
  - Lee la configuración del proveedor activo del parámetro SSM `/<prefix>/auth/service`, con
    caché de 5 minutos.
  - Valida la firma RS256 contra el JWKS del emisor, `iss`, `exp` e `iat`, y el scope requerido.
  - **Cognito:** exige `token_use=access` y un `client_id` de la lista permitida. Los access
    tokens de Cognito no traen `aud`.
  - **Auth0:** exige que `aud` contenga la audience configurada. El scope puede venir en `scope`
    o en `permissions` (RBAC).
  - **Fail-closed:** sin configuración, o con un token ausente o inválido, responde 401.
  - API Gateway cachea la política Allow 5 minutos, igual que la caché de la configuración.
- **Rutas admin** (`/admin/...`): las protege un autorizador de Cognito con el pool del stack. El
  token es el ID token, y la Lambda admin exige además el grupo `admins` (si no, responde 403).
- **Datos públicos del IdP:** van en SSM, porque no son secretos: issuer, audience, client ids y
  scope.
- **Secreto del cliente de prueba:** solo sirve para «Probar conexión» y la prueba de 200 del
  pipeline.
  - Va en Secrets Manager, cifrado con la llave del proyecto.
  - El portal solo lo puede escribir: la API nunca lo devuelve.
- **Lo que no se hizo:** no se inventó ningún mecanismo de autenticación propio. Se usan los
  tokens OIDC estándar de los proveedores.

## Consecuencias

- Cambiar de proveedor tarda como máximo 5 minutos en aplicar, sin despliegue.
- La prueba de humo `VerifyAuth` comprueba que todas las rutas respondan 401 sin token. Si hay un
  cliente de prueba guardado, comprueba también un 200 con un token del IdP.
- `test_every_method_has_an_authorizer` hace fallar los tests de infraestructura si una ruta,
  salvo el preflight OPTIONS, queda sin autorizador.
