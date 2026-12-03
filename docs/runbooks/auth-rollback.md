<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runbook: revertir el IdP de la API de servicio

Cuándo usarlo: alguien guardó un proveedor equivocado o no autorizado en «Autenticación de la API»
y los clientes reciben 401, o hay que volver a una configuración anterior.

La configuración activa es el parámetro SSM `/<prefix>/auth/service`. SSM guarda el historial de
versiones, así que el rollback no necesita una ruta nueva de la API. El autorizador lee el cambio
en menos de 5 minutos (caché de 300 s), sin redesplegar.

Requisitos: credenciales de AWS con permisos sobre ese parámetro y su historial. Sustituye
`<prefix>` y `<region>` por los valores de `infra/config/<env>.yaml`. Los pasos 1 y 2 son de solo
lectura. El paso 3 escribe en SSM: pide confirmación a quien responde por el entorno antes de
ejecutarlo.

## Pasos

1. Lista las versiones del parámetro, con fecha y autor (`LastModifiedUser`):
   ```bash
   aws ssm get-parameter-history --name /<prefix>/auth/service --region <region> \
     --query 'Parameters[].{v:Version,at:LastModifiedDate,by:LastModifiedUser,value:Value}'
   ```
2. Elige la última versión buena y revisa su valor (issuer o dominio, client ids, scope).
3. Restáurala como un valor nuevo:
   ```bash
   aws ssm put-parameter --name /<prefix>/auth/service --region <region> \
     --type String --overwrite --value '<JSON de la versión elegida>'
   ```
4. Comprueba, en un máximo de 5 minutos:
   - `make smoke-api ENV=<env>`: cada ruta responde 401 sin token.
   - Una llamada con un token del IdP restaurado responde 200.
   - En el portal, «Probar conexión».

## Lo que debes saber

- **Lista de emisores permitidos.** Si `auth.allowed_issuers` no está vacío, el autorizador
  rechaza (401) cualquier configuración cuyo emisor no esté en la lista, también si se escribió
  directo en SSM. Para permitir otro emisor, edita `infra/config/<env>.yaml`, revisa el cambio y
  despliega. No se cambia desde el portal. Con la lista vacía, `make preflight` y el pipeline solo
  avisan en `dev` y fallan en cualquier otro entorno.
- **Secreto del cliente de prueba.** Está ligado al host de tokens con el que se guardó. Si
  restauras un proveedor con otro host, «Probar conexión» devuelve `tokenHostChanged` y no envía
  nada. Guarda el secreto de nuevo en el portal.
- **Qué se registra.** Cada cambio y cada prueba escriben en el log del Lambda admin-auth (`<prefix>-admin-auth`)
  (`actor`, proveedor y emisor) sin el secreto. Sirve para saber quién cambió el IdP.
- **Si no hay una versión buena.** Borra el parámetro con `aws ssm delete-parameter` solo con
  aprobación del responsable. Sin configuración la API de servicio responde 401 a todo
  (fail-closed). Después configura el proveedor en el portal.
