<!-- SPDX-License-Identifier: Apache-2.0 -->
# doc-validator

Validador de documentos PDF en AWS, **marca blanca**. Quien lo despliega define desde un portal
admin:

- los tipos de documento;
- sus muestras;
- el proveedor de identidad (IdP) que protege la API;
- los canales de notificación.

No hace falta tocar código para nada de esto.

## Qué hace

1. **Detecta documentos sin contenido sin usar IA (FastGate).** Cubre páginas en blanco,
   escaneos vacíos, formularios vacíos (con las plantillas que se suben) y fotos que no son
   documentos. La meta es una detección de al menos 95%.
2. **Valida el tipo** con un agente (Strands con Claude) y una Knowledge Base de Bedrock armada
   con las muestras de cada tipo.
3. **Extrae información** y la devuelve en JSON:
   - certeza del tipo;
   - sujetos;
   - direcciones;
   - organizaciones;
   - fechas y montos;
   - los campos propios del tipo;
   - un resumen.

   No compara nombres: solo informa lo que encuentra.
4. **Publica eventos** en un bus de EventBridge propio, con los canales elegidos en el portal. Ver
   [docs/events.md](docs/events.md).

**Resumen de la solución (problema, situación, tareas, acciones y resultados):**
[docs/solution-overview.md](docs/solution-overview.md).
**Contrato de la API:** [docs/api/openapi.yaml](docs/api/openapi.yaml).
**Decisiones de diseño:** [docs/adr/](docs/adr/).
**Plan y estado de las tareas:** [docs/plan/tasks.md](docs/plan/tasks.md).

## Arquitectura

```
Sistema externo ──(token Auth0 o Cognito existente)──▶ API Gateway + WAF ──▶ Lambda api
Portal admin ─────(Cognito del stack, grupo admins)──▶   /admin/*        ──▶ Lambda admin / admin-auth (IdP)
POST presigned ──▶ S3 documents ──EventBridge──▶ FastGate ──▶ cribado (agente) ──▶ DynamoDB
submit ──▶ Step Functions (Prepare → Map → Finalize) ──▶ agente + Knowledge Base (S3 Vectors)
resultados ──▶ bus idp-events ──▶ idp-audit (CloudWatch) · consumidores por canal
```

Con una sola llamada se crea una solicitud de hasta 20 documentos:

1. `PUT /requests/{requestId}` con `documents[]` devuelve un formulario POST presigned por
   documento (`upload`: `url`, `method: POST`, `fields`, `expiresAt`, `maxBytes`).
2. El cliente sube cada PDF directo a S3, sin pasar por la API ni enviar el token.
3. `POST /requests/{requestId}/submit` inicia la validación.
4. El cliente consulta `GET /requests/{requestId}` hasta que la solicitud esté en `COMPLETED`.

### Subida de documentos (POST presigned)
El cliente envía `multipart/form-data` a `upload.url`: primero cada entrada de `upload.fields`, en
orden, y al final el archivo en la parte `file`. S3 responde 204.
```bash
# Una opción --form-string por cada entrada de upload.fields (key, Content-Type, policy, firma,
# cifrado KMS), en orden, y el archivo al final:
curl -sS --fail -X POST \
  --form-string "key=requests/REQ-1/DOC-01.pdf" --form-string "Content-Type=application/pdf" \
  -F "file=@informe.pdf;type=application/pdf" "$UPLOAD_URL"
```
[`examples/curl-demo/run.sh`](examples/curl-demo/run.sh) arma el formulario desde `fields` con `jq`.
- **Límite de tamaño:** `storage.max_upload_bytes` en `infra/config/<env>.yaml` (por defecto
  104857600 = 100 MiB; mínimo 1 MiB, máximo 100 MiB porque FastGate carga el PDF completo en
  memoria). La política del POST lleva `content-length-range` de 1 a ese valor, así que S3 rechaza
  un archivo mayor (o vacío) con 400 `EntityTooLarge`/`EntityTooSmall`. La API lo informa en
  `upload.maxBytes` y el portal lo revisa antes de enviar.
- **Defensa en profundidad:** FastGate vuelve a comprobar el tamaño (variable `MAX_UPLOAD_BYTES`)
  y borra el objeto si lo supera (`ERROR_UNREADABLE`, `TOO_LARGE`), por si llegó por otra vía.
- Para cambiarlo, edita `storage.max_upload_bytes` y vuelve a desplegar. `fastgate.max_file_mb` ya
  no fija el límite: infra lo calcula a partir de `storage.max_upload_bytes`.
- Los límites de API Gateway (10 MB) y Lambda (6 MB) no aplican: el PDF va directo a S3.
- Las muestras del portal admin (`POST /admin/document-types/{typeId}/samples`) siguen con PUT
  presigned (`Upload`), máximo 20 MiB por archivo.
- Para subir desde un navegador, agrega su origen a `storage.cors_allowed_origins` (el CORS del
  bucket permite `PUT` y `POST`).
### Cuota diaria de documentos por cliente
Cada identificador de cliente (`clientId` del token) puede registrar un número limitado de
documentos por día UTC. Sirve para acotar el costo de Textract y Bedrock si un cliente se
descontrola.
- **Configuración:** `processing.max_documents_per_client_per_day` en `infra/config/<env>.yaml`
  (por defecto 1000; mínimo 0, máximo 1000000). Infra lo pasa a las Lambdas de servicio y admin
  como `MAX_DOCUMENTS_PER_CLIENT_PER_DAY`. Para **desactivarla**, pon `0` o `null`: la API deja de
  consultar DynamoDB para la cuota.
- **Qué cuenta:** `PUT /requests/{id}` suma `len(documents)` solo si la solicitud es nueva (un
  reintento idempotente con el mismo cuerpo no consume). `PUT /requests/{id}/documents/{id}` suma 1.
  Si la operación falla después de cobrar (409, documento no registrado), se devuelve la cuota.
- **Al superarla:** la API responde `429` con `error.code = QUOTA_EXCEEDED` y un mensaje en el
  idioma configurado ("Se alcanzó el límite diario de documentos..."). El contador se reinicia a las
  00:00 UTC.
- **Dónde vive:** un ítem `QUOTA#app:<cliente>` / `DAY#<aaaammdd>` en la tabla de solicitudes, con
  `ttl` de 2 días. Las rutas "Probar validación" del portal usan el dueño `admin:<sub>` y el mismo
  límite.
- **Valor inválido:** si `MAX_DOCUMENTS_PER_CLIENT_PER_DAY` no es un entero (`abc`) o es negativo,
  `_quota_limit` (`backend/src/docval/api/service.py`) no falla: trata la cuota como ilimitada y
  registra `invalid_quota_limit` (solo el nombre de la variable).
- **Alcance:** la cuota es por identificador de cliente, así que usa un cliente por inquilino. El
  throttling de API Gateway y el WAF siguen activos y no dependen de esta cuota.
- Contrato: `docs/api/openapi.yaml` (`TooManyRequests`, `QUOTA_EXCEEDED`); tipos del portal en
  `portal/src/api/schema.d.ts`; la simulación del portal (`portal/src/mocks/handlers.ts`) responde
  429 cuando un archivo se llama `QUOTA-FULL.pdf`.
### Validación de muestras al hacer commit
`POST /admin/document-types/{typeId}/samples/commit` abre cada muestra con las mismas reglas que
FastGate (PDF legible, sin cifrar, con páginas, hasta 20 MiB y hasta `fastgate.max_pages_hard`
páginas). Una muestra inválida se **borra** del bucket (objeto y `.metadata.json`), no genera
metadatos de la Knowledge Base y se informa en `failures` con un código: `NOT_PDF`, `CORRUPT`,
`TOO_LARGE`, `EMPTY_FILE`, `ENCRYPTED`, `NO_PAGES` o `TOO_MANY_PAGES`. Una plantilla `TEMPLATE`
sin contenido (`EmptyTemplate`) se conserva y se informa. `samples` cuenta solo las válidas. El
log registra el actor, los conteos y la clave y el `sha256` de cada muestra, nunca el contenido.
El tamaño se revisa con el listado del bucket antes de descargar: una muestra de más de 20 MiB
se borra como `TOO_LARGE` sin leerla en memoria.
Para volver a una versión anterior de una muestra o de las huellas:
[docs/runbooks/samples-rollback.md](docs/runbooks/samples-rollback.md).

### Límites e integridad de FastGate

- **Límites duros** (`fastgate:` en `infra/config/<env>.yaml`): `max_pages_hard` (500 por defecto,
  1 a 5000, y no menor que `max_pages`). Un PDF con más páginas termina en `ERROR_UNREADABLE` con
  código `TOO_MANY_PAGES`. `max_render_pixels` (40 000 000 por defecto) limita los píxeles de cada
  página al renderizarla (se reduce la escala); protege contra páginas con MediaBox gigante.
  `max_pages` sigue siendo el número de páginas que se analizan.
- **Integridad:** FastGate guarda el `sha256` del PDF que analizó en su registro. Si el objeto se
  reemplaza después (misma clave), la revisión por IA no se ejecuta: el documento queda en
  `NEEDS_REVIEW` con el flag `content_changed` y la razón correspondiente, y se publica
  `idp.document.needs_review`. Los registros sin `sha256` (anteriores) se validan como antes.
- **Concurrencia reservada (opcional):** `processing.fastgate_reserved_concurrency` (1 a 1000,
  sin valor por defecto) reserva ejecuciones para FastGate. Ojo: el despliegue falla si la cuenta
  queda con menos de 100 ejecuciones sin reservar. Cambiarlo requiere desplegar, y el despliegue
  necesita aprobación del usuario.

### Endurecimiento de la capa de IA
- **Texto del documento = datos.** `sanitize_page_text` reemplaza `<` y `>` por `&lt;`/`&gt;` cuando
  forman `<document>`, `</document>`, `<page` o `</page` (sin distinguir mayúsculas, con espacios
  opcionales), tanto en el mensaje inicial como en la herramienta `get_page_text`. Así el texto de
  una página no puede cerrar el bloque `<document>` ni simular otra página.
- **`suspected_instructions`:** el agente marca `true` si el documento intenta darle instrucciones.
  Si el resultado habría sido `VALID`, pasa a `NEEDS_REVIEW` con el flag `suspected_instructions`
  y la razón `reason.suspectedInstructions` (es/en). Un tipo equivocado o un "no es documento" no
  cambian. Una marca falsa no cambia nada más.
- **Versión del prompt:** `PROMPT_VERSION` pasa a `docval-agent-v2`. Las observaciones guardadas
  con `docval-agent-v1` no se reutilizan: se recalculan (el caché de observaciones se invalida).
  Las observaciones anteriores sin el campo se leen con `suspected_instructions=false`.
### Evaluación adversarial (informativa)
`make eval-adversarial` genera el split `adversarial` (semilla 2042; `near_white_text`,
`pixel_noise`, `perturbed_template`, `doc_like_image`, 4 archivos cada uno) y mide FastGate. Es
solo informativo: imprime `INFORMATIONAL (not a gate)`, la detección por subcategoría, escribe
`eval/reports/fastgate-adversarial.json` y termina siempre con código 0. No forma parte de
`--split all` (solo `dev` y `test`), de `make dataset-verify` ni del umbral de 95 %. Se espera
que `near_white_text` (texto nativo casi blanco) sea débil.
## Recomendaciones
- **Bedrock Guardrails (opcional, desactivado por defecto):** moderación de contenido, por ejemplo
  para documentos del sector justicia con lenguaje ofensivo. No está implementado. Activarlo es
  una decisión de quien despliega y tiene costo.
- **MFA para los administradores (recomendado):** pon `admin.mfa: required` (TOTP) en
  `infra/config/<env>.yaml`. El valor por defecto sigue siendo `optional` (también en
  `infra/config/example.yaml`) para no cambiar el comportamiento de los despliegues existentes.
  Es solo una recomendación: este proyecto no lo exige.
## Requisitos

- Python 3.12 y [`uv`](https://docs.astral.sh/uv/).
- Node 22 o 24 LTS, para CDK y el portal.
- Credenciales de AWS para la cuenta destino. Solo hacen falta para desplegar.

## Guía rápida

```bash
make install && make portal-install     # dependencias
make check-all                          # detect-secrets, ruff, tests de Python y del portal
make demo                               # recorrido local sin AWS (FastGate + eval + agente simulado)
make portal-dev                         # portal en http://127.0.0.1:5173 con la API simulada
```

## Despliegue en una cuenta nueva

1. Copia `infra/config/example.yaml` a `infra/config/<env>.yaml`. Ese archivo no se versiona. Ajusta:
   - `account`, `region` y `prefix`;
   - los modelos de Bedrock;
   - los orígenes CORS;
   - `auth.allowed_issuers` y `auth.allowed_token_hosts` (ver «Autenticación de la API»).
2. Prepara la cuenta:
   - Habilita en Bedrock el acceso a los modelos configurados (Claude y Titan Embeddings v2).
   - Si la cuenta y la región no tienen el bootstrap de CDK, ejecuta `make bootstrap ENV=<env>`.
     Esto crea recursos.
3. Despliega:

   ```bash
   make preflight ENV=<env>   # guarda de cuenta, Node y bootstrap (solo lectura)
   make diff ENV=<env>        # qué cambiaría (solo lectura)
   export ADMIN_EMAIL=admin@example.com   # obligatorio: sin esta variable el deploy falla
   make deploy ENV=<env>      # crea los stacks y el administrador del portal
   make smoke-api ENV=<env>   # cada ruta responde 401 sin token
   make portal ENV=<env>      # publica el portal con la config del despliegue
   ```

4. En el portal:
   1. **Tipos de documento:** crea los tipos, con sus indicadores y campos a extraer.
   2. **Muestras:** sube una carpeta por tipo con las subcarpetas `plantillas/` y `ejemplos/`.
   3. **Autenticación de la API:** elige Auth0 o un pool de Cognito existente. Opcionalmente,
      guarda un cliente de prueba y usa «Probar conexión». El emisor debe estar en
      `auth.allowed_issuers` si esa lista no está vacía.
   4. **Notificaciones:** define los canales y qué eventos recibe cada uno.
   5. **Marca:** nombre, logo (se sube con un botón), color e idioma.
   6. **Probar validación:** sube varios PDF y revisa los resultados.

Con `pipeline.enabled: true`, `make deploy` crea el pipeline y `make pipeline-push` lo ejecuta
(ADR 0006).

## Estructura

```
backend/    Librería core Python (docval): FastGate, agente, API, autorizador, handlers, CLI
infra/      App CDK (Python) + infra/config/<env>.yaml (solo example.yaml se versiona)
eval/       Negativos genéricos sintéticos y runner de evaluación (gate del pipeline)
portal/     Portal admin React + Vite + TypeScript (es/en)
examples/   Catálogo de ejemplo y consumidor de eventos de ejemplo
docs/       plan/, api/openapi.yaml, adr/, runbooks/, events.md
scripts/    Empaquetado de Lambdas, despliegue del portal, smoke tests, gate y pipeline
Makefile    Atajos; `make portal-audit` corre `npm audit` del portal
```

## Autenticación de la API
El proveedor de identidad (IdP) de la API de servicio se elige en el portal. Un administrador del
portal podría apuntarlo a un emisor ajeno, así que el despliegue fija una lista de emisores
permitidos que el portal no puede editar.

**Configuración** (`infra/config/<env>.yaml`; `example.yaml` solo trae placeholders):

```yaml
auth:
  allowed_issuers:           # emisores completos, https, sin comodines. [] = cualquier emisor (WARN en dev, FALLA en otros entornos)
    - https://cognito-idp.us-east-1.amazonaws.com/us-east-1_EXAMPLE   # pool de Cognito
    - https://tenant.example.auth0.com/                               # tenant de Auth0
  allowed_token_hosts: []    # solo dominios propios de Cognito (el dominio estándar no necesita entrada)
```

- `allowed_issuers` llega como `AUTH_ALLOWED_ISSUERS` al Lambda admin-auth y al autorizador.
  `allowed_token_hosts` llega como `AUTH_ALLOWED_TOKEN_HOSTS` al Lambda admin-auth.
- Vacía, la lista permite cualquier emisor válido. En el entorno `dev`, `make preflight` y el paso
  de configuración del pipeline (`scripts/ci_prepare_config.py`) muestran `WARN`. En cualquier otro
  entorno **fallan** (código de salida distinto de 0) y no se despliega. Quien despliega agrega su
  emisor en `infra/config/<env>.yaml`; no hay emisores por defecto.
- Cambiarla es un despliegue revisado. Eso actúa como aprobación del cambio de emisor.

**`PUT /admin/settings/auth`:**
- Rechaza con 400 un emisor fuera de la lista (`config`: `issuerNotAllowed`).
- Con Cognito, `tokenDomain` debe ser `<nombre>.auth[-fips].<región del pool>.amazoncognito.com` o
  estar en `allowed_token_hosts` (`config`: `tokenHostNotAllowed`).
- El autorizador aplica la misma lista al leer SSM (fail-closed), también si SSM se escribió por
  otra vía.
- Registra `actor`, proveedor y emisor, sin el secreto. Al guardar un secreto lo liga al host de
  tokens. Borrar el secreto quita ese vínculo.
- `GET` devuelve `allowedIssuers` (solo lectura). El portal lo muestra.

**`POST /admin/settings/auth/test`:**
- No sigue redirecciones y rechaza hosts que resuelven a direcciones no públicas.
- Lee como máximo 64 KB de respuesta.
- Si el host de tokens cambió después de guardar el secreto, no envía nada y responde
  `{ ok: false, step: config, error: tokenHostChanged }`. Guarda el secreto de nuevo.
  Un secreto anterior a este cambio, sin vínculo, sigue funcionando.

**Auth0, `allowedClientIds` (opcional):** lista de `azp`/`client_id` aceptados. Sin ella se acepta
cualquier aplicación del tenant con el audience y el scope correctos, y el portal muestra una
advertencia.

**Caché de JWKS:** el authorizer guarda las claves del IdP en memoria por URL. Son frescas 1 hora;
si el IdP no responde, se sirve la última copia buena hasta 24 horas; un `kid` desconocido provoca
como máximo una descarga cada 5 minutos (100 tokens con un `kid` falso cuestan una sola descarga).
Sin copia previa y con el IdP caído, se deniega (fail-closed). Se rechazan `alg=none`, tokens sin
`kid` y cualquier algoritmo distinto de RS256 (incluido HS256 firmado con la clave pública).
**Llamadas salientes solo por https:** la descarga de JWKS, las subidas con URL prefirmada y los
scripts de humo usan `docval.httpsonly.open_https`, que rechaza `file:`, `ftp:` y `http:` antes de
conectar (los escáneres de código marcan `urllib.request.urlopen` por aceptar otros esquemas).
Los hallazgos de Bandit que quedan son falsos positivos con `# nosec` (valores ficticios en pruebas
y una plantilla JSON `{}` que no es una contraseña). Para Semgrep no se usan comentarios
`# nosemgrep` (el escáner de la organización no los respeta): las pruebas de tokens forjados usan una
clave HS256 aleatoria generada en tiempo de ejecución y construyen a mano el token `alg=none`, y
`scripts/audit_deps.py` ejecuta un comando estático y pasa los requisitos por stdin.
**Concurrencia del authorizer (opcional):** `api.authorizer_reserved_concurrency` (1 a 1000, sin
valor por defecto) reserva ejecuciones para el authorizer. El despliegue falla si la cuenta queda
con menos de 100 sin reservar. Cambiarlo requiere desplegar, y el despliegue necesita aprobación.
**Rollback:** [docs/runbooks/auth-rollback.md](docs/runbooks/auth-rollback.md) (historial del
parámetro SSM, sin ruta nueva en la API).

**Dónde está el código:** `backend/src/docval/auth/` (`config.py`, `verify.py`, `authorizer.py`) y
`backend/src/docval/api/admin.py`; `infra/docval_infra/{config,api_stack}.py`;
`portal/src/features/AuthSettingsPage.tsx`; contrato en `docs/api/openapi.yaml`;
`scripts/preflight.py`.

## Seguridad

- **Ninguna ruta sin autorizador.** Un test de synth lo verifica. Sin IdP configurado, la API de
  servicio responde 401.
- **Almacenamiento privado:** buckets privados con Block Public Access y KMS, que aceptan solo la
  llave del proyecto. Los formularios POST y las URLs presigned vencen a los 15 minutos; S3
  aplica el límite de tamaño de la política del POST.
- **Secreto de solo escritura:** el secreto del cliente de prueba va en Secrets Manager y la API
  nunca lo devuelve.
- **Sin permisos de prueba de consola:** las integraciones Lambda de la API no crean los permisos
  `test-invoke-stage` de API Gateway. Así la política de recursos del Lambda admin se mantiene bajo
  el límite de 20 KB de Lambda. Para probar una ruta, llama a la etapa desplegada.
- **Lambdas separados por permiso:** los ajustes del IdP (`GET/PUT /admin/settings/auth` y
  `POST /admin/settings/auth/test`) los sirve el Lambda `<prefix>-admin-auth`, con su propio rol.
  Solo ese rol lee y escribe el parámetro SSM y el secreto (más la tabla de configuración y la
  llave KMS). El Lambda `<prefix>-admin` (catálogo, muestras, notificaciones, marca) no tiene
  permisos de SSM ni de Secrets Manager, y el de servicio tampoco. Ambos siguen detrás del
  autorizador de Cognito y del grupo `admins`. Al desplegar este cambio, API Gateway cambia la
  integración de esas tres rutas.
- **Límite de permisos opcional (`iam.permission_boundary`, por defecto `false`):** con `true`,
  cada rol de Lambda de las pilas `api` y `processing` recibe una política administrada como
  límite. Solo permite los servicios que usa el proyecto (DynamoDB, S3, KMS, SSM, Secrets Manager,
  Textract, Bedrock, EventBridge, Step Functions, Logs, X-Ray y SQS) y deniega `iam:*`,
  `organizations:*` y `account:*`. Es un techo, no un permiso. No cubre las Lambdas de ejemplo
  (`examples.enabled`). Pruébalo primero en un entorno de pruebas y haz una subida de punta a
  punta antes de activarlo en otro lado.
- **Sin datos personales en eventos ni logs:** ni nombres ni contenido de documentos. Un test
  recorre el flujo completo y comprueba que ningún log contiene datos extraídos, texto, etiquetas
  ni referencias externas (`backend/tests/test_api.py`).
- **Auditoría de quién hizo qué (solo código, sin recursos nuevos):**
  - Cada llamada a la API de servicio registra `owner` (`app:<clientId>`) en el log `api`.
  - Cada cambio del portal admin (tipos, muestras, IdP, notificaciones, marca) registra el
    `actor` (`admin:<sub>`) en el log del Lambda admin: mensaje `admin change` con `action`, más
    `commit` y `auth settings`. Solo ids y contadores, nunca contenido ni secretos.
  - El access log de API Gateway añade `principal` (rutas de servicio) y `adminSub` (rutas admin).
  - Las alertas, el trail y la política del bus se describen en las secciones siguientes. Son
    opcionales, salvo la política del bus.
- **Un cliente = un tenant.** Una solicitud solo la ve quien la creó (404 para otro cliente). El
  `PUT` de un id ajeno responde 409. Ver [ADR 0007](docs/adr/0007-tenant-model.md). Usa UUIDv4 como
  `requestId`.
- **Servidor de desarrollo local:** el portal de desarrollo solo escucha en `127.0.0.1`.

### Política del bus `idp-events` (`events.restrict_publishers`, por defecto `true`)
Una política de recursos del bus (`AWS::Events::EventBusPolicy`, en la pila `processing`)
**deniega `events:PutEvents`** a cualquier principal que no sea uno de los cuatro roles de
procesamiento (`fastgate`, `validate-document`, `screen-document`, `workflow`). Así nadie más puede
publicar eventos falsos de aprobación o rechazo. Los eventos internos (`docval.internal`) van al bus
por defecto y no se restringen.
- **Otros publicadores:** agrega sus roles en `events.publisher_role_arns`
  (`arn:aws:iam::<cuenta>:role/<nombre>`). Con `restrict_publishers: false` no se crea la política.
- **Quién crea reglas** en el bus lo decide el IAM de la cuenta (`events:PutRule`,
  `events:PutTargets`); este proyecto no lo restringe. Ver [docs/events.md](docs/events.md).
- **Antes de activarla en otro lado:** despliega en un entorno de pruebas y haz una subida de punta
  a punta. Los intentos denegados suman a la alarma `PutEventsApproximateFailedCount`.

### Retención de `work/` y cifrado del log de auditoría
- **`storage.work_retention_days`** (por defecto `null` = `min(7, retention_days)`): los resultados
  intermedios (`work/`, FastGate y agente) expiran antes que los PDF mediante la regla `expire-work`
  del bucket de documentos. No puede superar `retention_days`. Una solicitud que se envía después de
  ese plazo se valida sin la compuerta guardada de FastGate (`read_gate` devuelve `None`).
- **KMS en el log de auditoría:** el log group `/aws/events/<prefix>-idp-audit` se cifra con la
  llave de datos del proyecto; la política de la llave permite a `logs.<región>.amazonaws.com` usarla
  solo para ese log group. Al desplegar sobre un log group existente, CloudFormation lo reemplaza
  y el historial anterior queda en el log group viejo hasta su vencimiento.

### Logo de la marca (subida con botón)
El portal ya no pide una URL: «Marca» tiene un botón **Subir logo** y **Quitar logo**
(`portal/src/features/BrandingPage.tsx`, textos es/en en `portal/src/i18n/messages.ts`). Formatos:
PNG, JPEG y WEBP, máximo 512 KiB y 4096 px por lado. **No se acepta SVG** (riesgo de script en el
mismo origen). Contrato: `docs/api/openapi.yaml` (`LogoUploadBody`, `LogoUploadResponse`,
`BrandingSettings.logoUrl` de solo lectura); tipos en `portal/src/api/schema.d.ts` y
`portal/src/api/types.ts`; llamadas en `portal/src/api/client.ts`; helpers de subida en
`portal/src/api/upload.ts`; simulación en `portal/src/mocks/handlers.ts`.
1. `POST /admin/settings/branding/logo` con `{contentType, size}` devuelve un PUT presigned a un
   objeto temporal (`branding/pending/logo` en el bucket de muestras, que la KB no ingiere). El WAF
   bloquea cuerpos de más de 8 KB, por eso el navegador sube directo a S3.
2. `POST /admin/settings/branding/logo/commit` lee el tamaño con `head_object`, decodifica la
   imagen con Pillow y decide por el contenido real (el `contentType` declarado no se confía).
   Si es válida la guarda como `branding/logo-<hash>.<ext>` en el bucket del portal, con caché
   inmutable, borra el temporal y el logo anterior, y fija `logoUrl` a la ruta relativa
   `/branding/logo-<hash>.<ext>` (CloudFront la sirve con `img-src 'self'`). Si no es válida, borra
   el temporal y responde 400 con el campo `logo`: `invalidImage` o `tooLarge`. Sin subida previa:
   404.
3. `DELETE /admin/settings/branding/logo` borra el logo.
- `PUT /admin/settings/branding` ignora `logoUrl`: el servidor conserva el valor guardado. Los
  logos `https://` guardados antes se siguen mostrando (y se pueden quitar).
- Con `portal.enabled: false` no existe el bucket del portal y las rutas de escritura responden
  409. El rol del Lambda admin recibe `s3:PutObject`/`s3:DeleteObject` solo sobre `branding/*` del
  bucket del portal (`infra/docval_infra/api_stack.py`). `make portal` sube con `upload_file` sin
  borrar, así que un redespliegue del portal no elimina el logo
  (`scripts/deploy_portal.py` no cambia).
- Código del logo: rutas en `backend/src/docval/api/admin.py`; `presigned_put` con tipo de contenido
  configurable en `backend/src/docval/api/service.py`; validación de `logoUrl` en
  `backend/src/docval/settings.py`; mensajes `field.invalidImage` y `field.tooLarge` en
  `backend/src/docval/messages/{es,en}.json`. Tests: `backend/tests/test_admin.py`,
  `portal/src/App.test.tsx`.
### Borrado de tipos con documentos en proceso
`DELETE /admin/document-types/{typeId}` responde 409 `CONFLICT` mientras exista un registro de ese
tipo con `processing_state = PROCESSING` (`Store.has_active_documents` en
`backend/src/docval/store.py`). `PENDING_UPLOAD` y `UPLOADED` no cuentan, así que una subida
abandonada no bloquea el borrado. La tabla no tiene índice por tipo, así que hace un `Scan` con
filtro que se detiene en el primer resultado y se limita a 100 páginas; al llegar al límite
registra una advertencia y **permite** el borrado (el TTL de 90 días acota la tabla). Solo el rol
del Lambda admin tiene `dynamodb:Scan` sobre la tabla de solicitudes. Un tipo inexistente sigue
dando 404, y la negativa no cambia nada (ni catálogo ni muestras). Tests: `backend/tests/test_admin.py`
y `backend/tests/test_store.py`.
### Filtro de la Knowledge Base
`BedrockKnowledgeBase.search` (`backend/src/docval/agent/knowledge.py`) envía el filtro
`documentType` al servidor y además descarta cualquier resultado cuyo metadato `documentType`
exista y sea otro. Los resultados sin metadato se conservan. Cada pasaje se corta a 4000
caracteres. El riesgo residual (T009) sigue abierto: las muestras son sintéticas y no se registra
ninguna aceptación. Tests: `backend/tests/test_agent.py`.
### Secreto del IdP: protección y rotación
- **Política de recursos opcional:** `auth.restrict_secret_access: true` crea una política en el
  secreto del IdP (`secretsmanager.CfnResourcePolicy`, en la pila `api`) con un Deny de
  `GetSecretValue` y `PutSecretValue` para todo principal que no sea el rol `admin-auth` ni esté en
  `auth.secret_allowed_role_arns`. **Agrega ahí el rol `VerifyAuth` del pipeline** si lo usas. Por
  defecto es `false` (sin política).
- **Rotación:** el secreto pertenece al IdP externo, así que no hay Lambda de rotación. Sigue
  [docs/runbooks/secret-rotation.md](docs/runbooks/secret-rotation.md) (cadencia sugerida: 90 días).
### Retención y claves (T029)
Valores por defecto (`infra/config/example.yaml`): `storage.retention_days: 30` (PDF),
`storage.record_ttl_days: 90` (registros en DynamoDB) y `work/` a 7 días. El bucket de documentos
**no tiene versionado a propósito**, así que un borrado o una expiración elimina el dato de forma
definitiva. Se cifra con la llave KMS del proyecto, cuya política es la de CDK por defecto (la
cuenta administra la llave; los roles de las Lambdas reciben solo `Decrypt`/`GenerateDataKey`).
Para cambiar la retención ajusta esas claves y redespliega. Los tests
(`infra/tests/test_stacks.py`, `infra/tests/test_config.py`) fijan estos valores. No se registra
ninguna aceptación de riesgo.
### Endurecimiento del portal y del pipeline
- **Tokens solo en memoria:** el portal guarda al usuario y sus tokens en memoria
  (`portal/src/auth/cognito.ts`, `InMemoryWebStorage`); en `sessionStorage` solo queda el estado
  PKCE, que debe sobrevivir a la redirección. Al recargar la página el portal vuelve a pasar por el
  Hosted UI, que reutiliza la sesión de Cognito si sigue activa.
- **Bucket del portal:** versionado con expiración de versiones anteriores a los 30 días
  (`infra/docval_infra/portal_stack.py`). `portal.writer_role_arns` (por defecto vacío) agrega un
  Deny de `s3:PutObject`/`s3:DeleteObject` a todo rol que no esté en la lista, salvo sobre
  `branding/*` (donde escribe el Lambda admin); incluye los roles que ejecutan `make portal`.
- **CSP exacta de la API:** `portal.api_host` (por defecto `null`) reemplaza el comodín
  `*.execute-api` de `connect-src` por el host exacto. El id de la API solo se conoce tras el
  primer despliegue: despliega, copia el host de `ApiUrl` y redespliega la pila `portal`.
- **Llave del bucket de CI:** `pipeline.ci_bucket_kms: true` crea una llave KMS con rotación
  para el bucket `ci` y da a los pasos del pipeline `Decrypt`/`GenerateDataKey` sobre ella
  (`infra/docval_infra/pipeline_stack.py`). Por defecto `false` (llaves administradas por S3).
- **`npm audit`:** el paso Synth corre `npm audit --omit=dev --audit-level=high` sobre el portal.
  `make portal-audit` lo corre a mano (necesita red; no forma parte de `make check`).
- **Valores nuevos en `infra/config/example.yaml`** (`auth.restrict_secret_access`,
  `auth.secret_allowed_role_arns`, `pipeline.ci_bucket_kms`, `portal.writer_role_arns`,
  `portal.api_host`) y en `infra/docval_infra/config.py`; `admin.mfa` queda en `optional`.
### Riesgos pendientes de firma
Estos riesgos solo se documentan; **no se registra ninguna aceptación**:
- **T027:** `detail.reasons` lleva la evidencia del agente y la cuota por cliente
  (`processing.max_documents_per_client_per_day`) limita el abuso.
- **T021 (parcial):** solo quedan los hosts de logos `https://` guardados antes de la subida
  directa; se pueden quitar con «Quitar logo».
- **T009, T020 y T029** siguen abiertos (ver las secciones anteriores).
### Alertas opcionales (`alerts.enabled`, por defecto `false`)
Con `alerts.enabled: true` se crea la pila `<prefix>-alerts`. Con el valor por defecto no se crea
ningún tópico, llave, alarma ni presupuesto. Código: `infra/docval_infra/alerts_stack.py`.
- **Tópico:** por defecto un tópico SNS cifrado con su propia llave KMS (rotación activa, SSL
  obligatorio). `alerts.email` agrega una suscripción por correo (hay que confirmarla). Si ya tienes
  un tópico, pon `alerts.topic_arn`: no se crea tópico ni llave, y su política debe permitir publicar a
  `events.amazonaws.com` y `cloudwatch.amazonaws.com`. `email` y `topic_arn` son excluyentes.
- **Reglas de EventBridge** (bus por defecto):
  - `alerts.parameter_change_rule`: cambio del parámetro SSM del IdP (`/<prefix>/auth/service`).
  - `alerts.secret_read_rule`: lectura del secreto del IdP por un rol que no sea el Lambda
    `admin-auth` ni esté en `alerts.secret_read_allowed_role_arns`. Requiere que CloudTrail entregue
    eventos de administración (la regla usa `ENABLED_WITH_ALL_CLOUDTRAIL_MANAGEMENT_EVENTS`). En
    modo pipeline, el paso `VerifyAuth` también lee el secreto: agrega su rol a
    `secret_read_allowed_role_arns`.
  - `events:PutEvents` es un evento de datos y no se registra por defecto, así que no hay regla
    para eso: se vigila con una alarma.
- **Alarmas de CloudWatch** (umbral = `>=`, datos faltantes no alarman):

| Alarma | Métrica | Umbral por defecto |
|---|---|---|
| Errores del autorizador | `AWS/Lambda` `Errors` | `authorizer_errors_per_5min: 5` |
| 4XX de la API | `AWS/ApiGateway` `4XXError` | `api_4xx_per_5min: 100` |
| Bloqueos del WAF (solo con `waf.enabled`) | `AWS/WAFV2` `BlockedRequests` | `waf_blocked_per_5min: 100` |
| Ejecuciones iniciadas | `AWS/States` `ExecutionsStarted` | `executions_started_per_hour: 200` |
| Límites de Bedrock | `AWS/Bedrock` `InvocationThrottles` | `bedrock_throttles_per_5min: 1` |
| Fallos de PutEvents | `AWS/Events` `PutEventsApproximateFailedCount` | `put_events_failures_per_5min: 1` |

- **Presupuesto:** `alerts.monthly_budget_usd` (requiere `alerts.email`) crea un AWS Budget mensual con
  avisos al 80 % y 100 % del gasto real.
- **Guardrails de Bedrock:** siguen como recomendación (moderación de contenido); no se crean.

### CloudTrail opcional (`cloudtrail.create`, por defecto `false`)
Crea un trail multirregión de eventos de administración, con validación de archivos, y un bucket
privado (`<prefix>-trail-<cuenta>`, código en `infra/docval_infra/trail_stack.py`, vence a `cloudtrail.retention_days`, 365 por defecto). Actívalo
solo si la cuenta no tiene ya un trail: un segundo trail puede duplicar el costo. Las alertas no lo
necesitan.

## Threat model

El modelo de amenazas cubre **este repositorio como solución reutilizable**, no un despliegue en
particular. Se puede leer en [`.threatmodel/doc-validator.md`](.threatmodel/doc-validator.md) e importar
en AWS Threat Composer desde [`.threatmodel/doc-validator.tc.json`](.threatmodel/doc-validator.tc.json).

- **Alcance:** API Gateway con WAF, los Lambdas, Step Functions, S3, DynamoDB, KMS, Secrets Manager,
  SSM, Textract, el agente y la Knowledge Base de Bedrock, el bus `idp-events`, el portal admin y el
  pipeline opcional. Quedan fuera el IdP externo, los consumidores de eventos y los servicios de AWS
  por dentro.
- **Fronteras de confianza:** 8 fronteras (entrada desde internet, autorizador, confianza en el IdP y
  su configuración, plano de control hacia datos y secretos, proceso hacia los almacenes, IA y OCR,
  salida de eventos y CI/CD) y 29 amenazas, cada una con su mitigación.
- **Severidades:** describen los valores por defecto del repositorio. Un control marcado como
  implementado existe en el código y en las pruebas; los que dependen de una opción (`alerts`,
  `cloudtrail`, `iam.permission_boundary`, `portal.api_host` y otras) están apagados por defecto.
- **Riesgo residual:** el modelo no registra ninguna aceptación. Indica cuáles riesgos son propios del
  diseño (por ejemplo T007, T008 y T010) y cuáles son brechas de configuración.
- **Antes de pasar a producción:** revisa los riesgos residuales abiertos y la lista «Deployer
  responsibilities per environment» (supuestos A054 a A057 del modelo): un archivo
  `infra/config/<env>.yaml` por entorno, `auth.allowed_issuers`, el IdP de servicio con
  `allowedClientIds`, los controles opcionales, ninguna cuenta ni credencial compartida entre entornos,
  la retención, el límite de tamaño de la subida, la cuota por cliente (respuesta 429), los
  consumidores del bus y la firma del riesgo residual por quien sea responsable del riesgo en tu
  organización.

## Licencia

Apache-2.0. Ver [LICENSE](LICENSE) y [NOTICE](NOTICE).
