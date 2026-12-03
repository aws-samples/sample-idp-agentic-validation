<!-- SPDX-License-Identifier: Apache-2.0 -->
# Plan de implementación: `doc-validator`, validador de documentos marca blanca

## Problema

Las soluciones de validación de documentos suelen quedar atadas a un solo caso de uso:

- el catálogo es un YAML dentro del código;
- las plantillas vacías y el prompt son de un tipo de documento concreto;
- solo se despliega con un proveedor de identidad.

El objetivo es un proyecto replicable y agnóstico. Quien lo despliega configura desde un portal
admin los tipos de documento, sus muestras, el IdP de los endpoints de servicio y los canales de
notificación, sin tocar código.

## Reglas para la ejecución

- **Ubicación.** Carpeta `doc-validator/` en la raíz del workspace, con el paquete Python
  `docval`.
- **Independencia.** El proyecto no importa código de ningún otro paquete del workspace y no
  modifica archivos fuera de `doc-validator/`.
- **Idioma.** El código y los identificadores van en inglés. La UI tiene español e inglés en
  archivos i18n, y los mensajes al usuario final también salen de i18n.
- **Licencia.** Cada archivo fuente lleva `SPDX-License-Identifier: Apache-2.0`.
- **Datos.** Solo datos sintéticos.
- **Lenguaje inclusivo.** Se usan `allowlist`/`denylist` y `primary`/`replica`.
- **Versiones fijas.** `==` en Python y versiones exactas en `package.json`. CDK requiere Node 22
  o 24, y la CLI de CDK va fijada en el Makefile, como en el resto del repositorio.
- **AWS.** No se despliega ni se crea ningún recurso sin avisar antes al usuario y tener su
  confirmación. Toda acción destructiva también requiere confirmación.
- **Nada sensible en git.** No se versionan IDs de cuenta, emails, secretos ni credenciales de
  Auth0. El `infra/config/<env>.yaml` real no se versiona; solo `example.yaml`.
- **Seguridad.** Antes de las tareas de API, portal y despliegue (Tasks 8, 9, 10, 13 y 14 a 17)
  se carga el skill `builder-security` y se sigue como política.
- **Commits.** Solo cuando el usuario lo pida, con `git add doc-validator/` y nunca con
  `git add -A`.
- **Complejidad baja.** Se reutiliza código y no se agregan capas innecesarias.

## Requisitos acordados

### Proyecto

- Carpeta `doc-validator/` y paquete `docval`.
- Límites:
  - 50 tipos;
  - 50 muestras por tipo;
  - 20 MB por muestra.
- La región es configurable; `us-east-1` por defecto.

### Portal admin

- Lo autentica un user pool de Cognito que crea CDK, con el grupo `admins`.
- Desde el portal se administran:
  - **tipos de documento:** etiquetas es/en, descripción, indicadores, `acceptedAlternatives`,
    `allowsMultiple` y `extractionFields`;
  - **muestras:** se suben por carpeta a S3 y se marcan como `TEMPLATE` (plantilla vacía) o
    `EXAMPLE` (ejemplo lleno);
  - el **IdP de servicio**;
  - los **canales de notificación**;
  - la **marca**.
- Incluye la pantalla **"Probar validación"**, que sube varios documentos con el mismo flujo de la
  API.

### Autenticación de servicio

- Hay un solo IdP activo, que elige quien despliega: un user pool de Cognito existente o Auth0.
- Los datos públicos del IdP van en SSM, en `/docval/{env}/auth/service`.
- El `client_secret` es opcional. Solo se usa para "Probar conexión" y va en Secrets Manager, en
  `docval/{env}/auth/service-client`. Desde el portal solo se puede escribir, nunca leer.
- Un Lambda authorizer OIDC genérico lee la configuración en tiempo de ejecución, con caché de 5
  minutos, así que cambiar de IdP no requiere redesplegar. Lo que valida:

  | Proveedor | Validación propia |
  |---|---|
  | Cognito | `client_id` contra la lista permitida |
  | Auth0 | `aud` |

  Con los dos proveedores valida además la firma (RS256 con JWKS), `iss`, `exp` y el scope
  requerido. Si no hay configuración, responde Deny.

### Validación

- **FastGate, sin IA.** Detecta `BLANK`, `EMPTY_FORM` y `NOT_DOCUMENT`, con una meta de detección
  de al menos 95%.
- **Huellas de formularios vacíos.** Se generan automáticamente a partir de las plantillas
  subidas.
- **Agente (Strands con Claude).** Valida el tipo con una Knowledge Base de Bedrock que usa S3
  Vectors y Titan Text Embeddings v2. La búsqueda se filtra por `documentType` mediante metadatos.
- **Sin comparación de nombres.** El agente devuelve un JSON con:
  - `typeConfidence`;
  - `subjects[]` (nombre y rol);
  - `addresses[]`;
  - `organizations[]`;
  - `dates[]`;
  - `amounts[]`;
  - `fields{}`: los campos propios del tipo, cada uno con su certeza;
  - `summary`.
- **Estados de un documento:**

  | Estado | Cuándo |
  |---|---|
  | `VALID` | El documento es válido |
  | `INVALID_NO_CONTENT` | Sin contenido; `noContentReason` = `BLANK` \| `EMPTY_FORM` \| `NOT_DOCUMENT` |
  | `INVALID_WRONG_TYPE` | No es del tipo solicitado |
  | `NEEDS_REVIEW` | Certeza baja |
  | `ERROR_UNREADABLE` | No es un PDF legible |

### Carga de varios documentos

- `PUT /requests/{id}` es idempotente, recibe
  `documents[]` (de 1 a 20) y devuelve un formulario POST presigned por documento (S3 aplica
  `storage.max_upload_bytes`).
- El cliente sube cada PDF directo a S3 y luego llama a `POST /requests/{id}/submit`.

### Eventos

- Bus propio `idp-events`, con estos detail-types:

  | detail-type |
  |---|
  | `idp.document.approved` |
  | `idp.document.rejected` |
  | `idp.document.needs_review` |
  | `idp.request.completed` |
  | `idp.request.failed` |

- `detail.channels` se llena con una regla global "resultado → canales" que se configura en el
  portal (`SETTINGS#notifications`). Los canales son etiquetas libres.
- CDK crea:
  - la regla `idp-audit`, que envía los eventos a CloudWatch Logs como target nativo, sin Lambda;
  - una regla de ejemplo por canal, sin target.
- El portal no crea reglas. Para cada canal muestra el patrón de evento listo para copiar.
- El sistema no envía nada por los canales.
- Hay un consumidor de ejemplo en `examples/notification-consumer/` con el comentario
  `# TODO: enviar por tu canal`. No se despliega por defecto.

### Infra y CI

- CDK en Python, con cdk-nag y WAF.
- Fail-closed: ninguna ruta queda sin autorizador.
- El pipeline corre lint, pip-audit, tests, synth, EvalGate y VerifyAuth.
- VerifyAuth comprueba que la API responda 401 sin token. Si el secreto está configurado,
  comprueba además un 200 con un token de Auth0; se prueba con un tenant de Auth0 propio de quien despliega.

## Diseño

```mermaid
flowchart LR
  subgraph Clientes
    EXT[Sistema externo<br/>token Cognito existente o Auth0]
    ADM[Portal admin<br/>CloudFront + S3]
  end
  EXT -->|Bearer| APIGW
  ADM -->|Bearer Cognito admin| APIGW
  subgraph API[API Gateway REST + WAF]
    APIGW{{rutas}}
    LA[Lambda authorizer OIDC<br/>lee SSM, caché de JWKS]
    CA[Autorizador Cognito admin]
  end
  APIGW -- /document-types, /requests/* --> LA
  APIGW -- /admin/* --> CA
  APIGW --> SVC[Lambda api]
  APIGW --> ADMIN[Lambda admin]
  SVC -->|presigned POST| DOCS[(S3 documents)]
  ADMIN -->|presigned PUT| SAMPLES[(S3 samples)]
  ADMIN --> CFG[(DynamoDB config)]
  ADMIN --> SSM[(SSM / Secrets Manager)]
  ADMIN -->|commit: huellas + StartIngestionJob| KB[Bedrock KB<br/>S3 Vectors]
  SAMPLES --> KB
  DOCS -->|EventBridge Object Created| FG[FastGate Lambda]
  FG --> SCR[Screen Lambda]
  SVC -->|submit| SFN[Step Functions<br/>Prepare → Map → Finalize]
  SFN --> VAL[Validate Lambda<br/>Strands + Claude]
  VAL --> KB
  FG & SCR & VAL & SFN --> REQ[(DynamoDB requests)]
  FG & SCR & VAL & SFN -->|events.publish| BUS[[EventBridge idp-events]]
  BUS --> AUD[regla idp-audit → CloudWatch Logs]
  BUS -.-> CH[reglas de ejemplo por canal<br/>sin target]
```

### Rutas

El contrato se escribe primero, en `doc-validator/docs/api/openapi.yaml`.

**Servicio** (Lambda authorizer):

- `GET /document-types`
- `PUT /requests/{requestId}`
- `GET /requests/{requestId}`
- `PUT|GET /requests/{requestId}/documents/{documentId}`
- `POST /requests/{requestId}/submit`

**Admin** (Cognito admin, grupo `admins`):

- `GET|PUT|DELETE /admin/document-types[/{typeId}]`
- `POST /admin/document-types/{id}/samples`: recibe la lista de archivos de la carpeta, cada uno
  con su `kind`, y devuelve una URL presigned PUT por archivo.
- `POST /admin/document-types/{id}/samples/commit`: genera las huellas y los `.metadata.json` e
  inicia la ingesta (`StartIngestionJob`). Si ya hay una ingesta en curso, responde "en cola".
- `GET /admin/document-types/{id}/samples` y `DELETE` de una muestra.
- `GET /admin/knowledge-base/status`
- `GET|PUT /admin/settings/auth` y `POST /admin/settings/auth/test`
- `GET|PUT /admin/settings/notifications`
- `GET|PUT /admin/settings/branding`
- `/admin/test/requests/*`: los mismos handlers de servicio, detrás del autorizador admin.

La dueña de cada solicitud es la aplicación cliente: su `client_id` o `sub`, tomado del contexto
del autorizador.

### Datos

| Almacén | Contenido |
|---|---|
| DynamoDB `requests` | Un registro por solicitud, con TTL |
| DynamoDB `config` | Tipos en `pk=CATALOG`, `sk=TYPE#{id}` (una sola Query trae el catálogo); `SETTINGS#notifications` y `SETTINGS#branding`; con PITR |
| S3 `documents` | Privado, con KMS, Block Public Access y lifecycle |
| S3 `samples` | `samples/{typeId}/{kind}/{file}.pdf` con su `.metadata.json`, y `fingerprints/{typeId}.json` |
| SSM | `/docval/{env}/auth/service`: JSON con `provider`, `issuer`, `audience` o `allowedClientIds`, y `requiredScope` |
| Secrets Manager | `docval/{env}/auth/service-client` |

### Decisión del agente

Las reglas se aplican en orden:

1. Si no es un documento → `INVALID_NO_CONTENT` / `NOT_DOCUMENT`.
2. Si el tipo detectado no está en `slot_accepts` → `INVALID_WRONG_TYPE` cuando la certeza es al
   menos `min_type_confidence`; si es menor, `NEEDS_REVIEW`.
3. Si la certeza es menor que `min_type_confidence` → `NEEDS_REVIEW`.
4. En cualquier otro caso → `VALID`.

La extracción se adjunta siempre que el documento pasa FastGate.

### Publicación de eventos

Una sola función, `events.publish(detail_type, detail)`, se llama desde tres puntos:

- el rechazo en vivo de FastGate o del cribado;
- el resultado de cada documento;
- el cierre de la solicitud, completada o fallida.

`detail` lleva `requestId`, `documentId`, `outcome`, `reason`, `channels`, la `extraction`
resumida y `occurredAt`.

## Tareas

- [x] **Task 1: Esqueleto del proyecto**
  - **Objetivo:** crear `doc-validator/` como workspace `uv` (`backend`, `infra`, `eval`), con:
    - un `Makefile` con `help`, `install`, `check` y `test`;
    - `ruff`, `pytest` y detect-secrets. `make precommit` llama a detect-secrets directamente,
      sin el framework pre-commit, para que funcione igual en una subcarpeta o en un repo propio;
    - `LICENSE`, `NOTICE` y `README`;
    - un `.gitignore` que excluya las configs reales, `.env` y el dataset;
    - `.kiro/steering/` con `product.md`, `tech.md` y `structure.md` en versión marca blanca.
  - **Tests:** un test de humo del paquete `docval`.
  - **Demo:** `make install && make check` pasa en verde.

- [x] **Task 2: Modelos, catálogo dinámico y mensajes**
  - **Objetivo:**
    - `models.py`: los estados, `NoContentReason`, `DocumentResult` y `Extraction`;
    - `catalog.py`: un `DocumentType` genérico con `id`, `labels{es,en}`, `description`,
      `indicators`, `allowsMultiple`, `acceptedAlternatives` y
      `extractionFields[{name, description, type}]`;
    - `CatalogSource`, con una implementación en memoria y otra en DynamoDB con caché;
    - `messages/{es,en}.json`.
  - **Guía:** reutilizar las validaciones del catálogo base: IDs duplicados y alternativas
    desconocidas o que se refieren al mismo tipo.
  - **Tests:** validación del catálogo, `slot_accepts` y mensajes en los dos idiomas.
  - **Demo:** `docval catalog --file examples/catalog/sample_catalog.yaml [--lang en]`.
  - **Hecho:** el `outcome` de cara al cliente es `APPROVED`, `REJECTED`, `NEEDS_REVIEW` o
    `PENDING`, igual que los nombres de los eventos. El JSON va en camelCase.

- [x] **Task 3: FastGate generalizado**
  - **Objetivo:**
    - copiar `fastgate/` sin cambiar su lógica ni sus umbrales;
    - crear `FingerprintSource`, con una implementación local y otra en S3 con caché;
    - crear `fingerprint_from_pdf(bytes)`.
  - **Tests:** fixtures sintéticos para estos casos:
    - página en blanco;
    - escaneo vacío;
    - foto;
    - formulario vacío, con una huella generada en el mismo test;
    - documento con contenido.
  - **Demo:** `docval fastgate archivo.pdf --template plantilla.pdf` responde `EMPTY_FORM`. Con
    un PDF lleno responde `PASS`.
  - **Hecho:** FastGate compara contra las plantillas de todos los tipos (un formulario vacío lo
    es en cualquier campo). Sin plantillas subidas, la capa L1 no aplica y el resto de FastGate
    funciona igual. Una plantilla con menos de `template_min_tokens` tokens se rechaza
    (`EmptyTemplate`), porque nunca podría coincidir. Formato en S3:
    `fingerprints/{typeId}.json`.

- [x] **Task 4: Negativos genéricos y evaluación local de FastGate**
  - **Objetivo:** crear `eval/` con:
    - un generador de negativos genéricos que reutiliza `negatives.py` e `images.py`. Genera
      páginas en blanco, escaneos vacíos, fotos que no son documentos, memes con texto, PDF
      ilegibles y páginas en blanco intercaladas;
    - un runner y métricas con intervalo de confianza de 95%.
  - **Tests:** reproducibilidad por sha256 y cálculo de las métricas.
  - **Demo:** `make eval-fastgate` muestra una detección de al menos 95%.
  - **Hecho:** el OCR del eval es `oracle` por defecto (devuelve el texto que dibujó el generador;
    todo lo demás es el código real) y `--ocr textract` mide con OCR real. Las imágenes con texto
    (memes, capturas) se excluyen de la métrica de FastGate: las rechaza el cribado del agente.

- [x] **Task 5: Agente con extracción y Knowledge Base**
  - **Objetivo:**
    - `AgentAssessment` con `is_document`, `detected_type`, `type_confidence`,
      `type_evidence` y `extraction`. `extraction` tiene la base fija más un `fields` dinámico,
      construido con los `extractionFields` del tipo;
    - un prompt neutro que conserva la protección contra prompt injection;
    - `KnowledgeProvider`, con una implementación local y `BedrockKnowledgeBase` (Retrieve
      filtrado por `documentType`);
    - `decide.py` sin comparación de nombres.
  - **Guía:** reutilizar las herramientas del assessor y `CachedAssessor`. Los IDs de modelo se
    leen de la configuración.
  - **Tests:** un modelo falso que cubra todas las ramas de `decide`, y la construcción del
    esquema de extracción para cada tipo.
  - **Demo:** `docval validate doc.pdf --type AUDIT_REPORT --fake-agent`. Con Bedrock real, solo
    con la aprobación del usuario.

- [x] **Task 6: Validación de punta a punta y store**
  - **Objetivo:** portar `validate.py` y `store.py`, con las tablas `requests` y `config`.
  - **Tests:** con moto, cubrir:
    - crear la solicitud;
    - registrar documentos;
    - guardar el resultado del gate y el resultado final;
    - las estadísticas de tiempo de procesamiento que alimentan el tiempo estimado.
  - **Demo:** `docval validate-request carpeta/ --types tipos.yaml`.

- [x] **Task 7: Publicación de eventos**
  - **Objetivo:**
    - `events.py` con `publish()` hacia `idp-events`;
    - `resolve_channels(outcome)`, que lee `SETTINGS#notifications`;
    - el esquema de `detail`.
  - **Tests:** la correspondencia resultado → canales, el detail-type de cada estado y un stub de
    `PutEvents`.
  - **Demo:** un test muestra `idp.document.rejected` con `channels: ["whatsapp","ses"]`.
  - **Hecho:** los canales salen de `SETTINGS#notifications` (tabla `config`). El evento interno
    de cribado (`document.screen`) va al bus `default`, no a `idp-events`.

- [x] **Task 8: Contrato y API de servicio**
  - **Objetivo:**
    - escribir `docs/api/openapi.yaml`, con las rutas de servicio, las rutas admin y los esquemas
      de eventos;
    - portar `api/app.py`. Cubre `document-types` (leído de la tabla `config`), crear la
      solicitud con formularios POST presigned, `PUT` de documento, `submit` y `GET`;
    - la dueña de la solicitud es la aplicación cliente, según el contexto del autorizador.
  - **Guía:** cargar `builder-security` antes de empezar.
  - **Tests:** pruebas de la API. Cubren idempotencia, 409, el límite de 20
    documentos y 404 para quien no es dueño.
  - **Demo:** los tests del handler recorren el flujo completo, desde crear la solicitud hasta el
    resultado.

- [x] **Task 9: API admin**
  - **Objetivo:** `api/admin.py` con:
    - CRUD de tipos;
    - presign de muestras, una URL por archivo de la carpeta, con su `kind`;
    - commit: genera las huellas de las `TEMPLATE` y los `.metadata.json`, inicia
      `StartIngestionJob` y responde "en cola" ante un `ConflictException`;
    - estado de la KB;
    - configuración de auth: los datos públicos en SSM y el secreto en Secrets Manager. El `GET`
      nunca devuelve el secreto;
    - "Probar conexión": pide un token con client credentials y lo valida con el mismo código del
      autorizador;
    - notificaciones y marca;
    - `/admin/test/requests/*`, que despacha a los handlers de la Task 8.
  - **Guía:** validar con Pydantic. Cargar `builder-security` antes de empezar.
  - **Tests:** con moto y un stub de bedrock-agent, verificar que:
    - el secreto no se devuelve;
    - se genera la huella;
    - se respetan los límites de 50 muestras y 20 MB.
  - **Demo:** un test sube 3 muestras y hace commit; aparecen la huella y la ingesta.

- [x] **Task 10: Lambda authorizer OIDC**
  - **Objetivo:** `auth/authorizer.py` con:
    - una política Allow/Deny;
    - el contexto `clientId` y `sub`;
    - caché de la configuración y del JWKS.
  - **Guía:** PyJWT con `PyJWKClient`. Cargar `builder-security` antes de empezar.
  - **Tests:** con llaves RSA y JWKS generados en el test, cubrir:
    - Cognito con `client_id` permitido y no permitido;
    - Auth0 con `aud` correcto e incorrecto;
    - token vencido;
    - scope faltante;
    - `iss` distinto;
    - sin configuración → Deny.

    Además, un test opcional marcado `aws` contra un tenant de Auth0 propio, con las
    credenciales en variables de entorno, nunca versionadas.
  - **Demo:** `pytest -k authorizer` pasa en verde y `make auth-test` funciona con un token real
    de Auth0.
  - **Hecho:** sin configuración, con un token ausente o inválido el autorizador responde 401. El
    test con Auth0 real está marcado `aws` y lee `AUTH0_DOMAIN`, `AUTH0_AUDIENCE`, `AUTH0_SCOPE`,
    `AUTH0_CLIENT_ID` y `AUTH0_CLIENT_SECRET`.

- [x] **Task 11: Infra base: config, Storage y Events**
  - **Objetivo:**
    - `infra/config.py` y `example.yaml`, con la guarda de cuenta, prefijo, región, modelos,
      límites, WAF y `examples.enabled`;
    - `StorageStack`: KMS, los buckets `documents`, `samples` y de logs, y las tablas `requests` y
      `config`;
    - `EventsStack`: el bus `idp-events`, la regla `idp-audit` hacia CloudWatch Logs y las reglas
      de ejemplo por canal, sin target;
    - cdk-nag.
  - **Tests:** aserciones de synth sobre Block Public Access, el cifrado y el target de la regla
    de auditoría.
  - **Demo:** `make synth ENV=dev` pasa sin hallazgos de cdk-nag.

- [x] **Task 12: Infra: Knowledge y Processing**
  - **Objetivo:**
    - `KnowledgeStack`: el bucket y el índice de S3 Vectors, y la KB con Titan v2 y un data source
      sobre `samples/`;
    - `ProcessingStack`: las Lambdas `fastgate`, `screen`, `validate` y `workflow`; Step
      Functions con Prepare → Map → Finalize; la regla `OnUpload`;
    - `build_lambdas.py`.
  - **Tests:** synth con IAM de mínimo privilegio: Retrieve solo sobre la KB, y Bedrock solo sobre
    los modelos de la configuración.
  - **Demo:** `make synth` y `make diff`.

  - **Hecho:** `make synth ENV=example` genera los 6 stacks con cdk-nag sin hallazgos. Las
    Lambdas se empaquetan en 4 paquetes (`api`, `auth`, `fastgate` + admin, `agent`).
- [x] **Task 13: Infra: ApiStack y primer despliegue**
  - **Objetivo:**
    - REST API con WAF;
    - el pool de Cognito admin con el grupo `admins`;
    - el autorizador de Cognito en `/admin/*` y el Lambda authorizer en las rutas de servicio;
    - las Lambdas `api` y `admin`, cada una con su rol;
    - CORS para el portal.
  - **Guía:** cargar `builder-security` antes de empezar.
  - **Tests:** un test de synth que falle si algún método, salvo OPTIONS, queda sin autorizador.
  - **Demo:**
    1. `make deploy ENV=dev`, solo con la confirmación del usuario.
    2. `make smoke-api` responde 401 sin token.
    3. Configurar Auth0 con `/admin/settings/auth` y repetir la prueba: responde 200 con un token
       de Auth0.

  - **Hecho:** desplegado en dev (6 stacks). `make smoke-api`: las 28 rutas responden 401 sin
    token o con uno inválido, y `GET /document-types` responde 200 con un token de Auth0.
    `make deploy` exige `ADMIN_EMAIL` y crea el administrador del portal.
- [x] **Task 14: Esqueleto del portal admin**
  - **Objetivo:** `portal/` con Vite, React y TypeScript, que incluye:
    - el login de Cognito con oidc-client-ts, copiado de `demo-portal/src/auth/cognito.ts`;
    - TanStack Query;
    - tipos generados desde `openapi.yaml`;
    - i18n es/en;
    - la marca leída de `/admin/settings/branding`;
    - la navegación;
    - mocks con MSW.
  - **Guía:** cargar `builder-security` antes de empezar.
  - **Tests:** vitest y Testing Library, con el login simulado.
  - **Demo:** `npm run dev` con mocks muestra el menú con la marca configurada.

- [x] **Task 15: Portal: tipos de documento y muestras**
  - **Objetivo:**
    - lista y formulario de tipos, con los campos de extracción y las alternativas;
    - subida de carpetas con `webkitdirectory`. El `kind` se elige por archivo o por subcarpeta
      (`templates/` o `examples/`);
    - progreso por archivo con XHR, reutilizando `upload.ts`;
    - commit y estado de la KB.
  - **Guía:** cargar `builder-security` antes de empezar.
  - **Tests:** el formulario, la cola de subida y los errores por archivo.
  - **Demo:** contra dev, subir una carpeta; aparecen la huella y la KB en estado `COMPLETE`.

  - **Pendiente:** la demo contra dev, después del despliegue. Con la API simulada funciona.
- [x] **Task 16: Portal: autenticación de servicio, notificaciones y marca**
  - **Objetivo:**
    - formulario de IdP con un selector entre Cognito existente y Auth0, campos propios de cada
      proveedor, el secreto de solo escritura y el botón "Probar conexión";
    - etiquetas de canal y la tabla resultado → canales, con el patrón de EventBridge listo para
      copiar en cada canal;
    - edición de la marca.
  - **Guía:** cargar `builder-security` antes de empezar.
  - **Tests:** la validación por proveedor, y que el secreto nunca se muestre.
  - **Demo:** configurar un Auth0 propio y comprobar que "Probar conexión" responde OK.
    Luego configurar `rejected → [whatsapp]`.

  - **Hecho:** «Probar conexión» con un Auth0 propio responde OK.
- [x] **Task 17: Portal: "Probar validación" y despliegue del portal**
  - **Objetivo:**
    - carga de varios documentos en una sola solicitud contra `/admin/test/requests/*`, con el
      tipo elegido por archivo, los rechazos en vivo y la opción de resubir;
    - submit con el tiempo estimado y polling;
    - un visor JSON del resultado y la extracción;
    - `PortalStack`: S3 y CloudFront con OAC y CSP.
  - **Guía:** cargar `builder-security` antes de empezar.
  - **Tests:** el flujo de carga con mocks y el visor de resultados.
  - **Demo:** subir 5 PDF: uno en blanco, un meme, uno de tipo incorrecto y dos válidos. Los
    resultados muestran sujetos, direcciones y resumen, y los eventos aparecen en el log group de
    `idp-audit`.

  - **Pendiente:** la demo en dev (`make portal`) y ver los eventos en `idp-audit`.
- [x] **Task 18: Pipeline y gate**
  - **Objetivo:** `PipelineStack`, con:
    - fuente S3, CodeConnections o CodeCommit;
    - Synth: lint, pip-audit, tests y synth;
    - EvalGate sobre los negativos genéricos y, si existen, las muestras del bucket del entorno.
      Exige:
      - una detección de al menos `primary_threshold`;
      - cero rechazos falsos de FastGate en las muestras `EXAMPLE`;
      - que las muestras `TEMPLATE` salgan como `EMPTY_FORM`;
    - VerifyAuth: 401 sin token y, si el secreto de Secrets Manager está configurado, 200 con un
      token de Auth0 obtenido con ese secreto;
    - `make pipeline-push`.
  - **Tests:** synth del pipeline, y los casos GO y NO-GO del gate.
  - **Demo:** `make pipeline-push` recorre el pipeline hasta el despliegue, con la confirmación del
    usuario.

  - **Pendiente:** `make pipeline-push`, con `pipeline.enabled: true` y la confirmación del
    usuario. `make gate` corre local.
- [x] **Task 19: Consumidor de ejemplo y documentación**
  - **Objetivo:**
    - `examples/notification-consumer/`: una regla con `channels: ["whatsapp"]` y una Lambda con
      `# TODO: enviar por tu canal`. Solo se despliega con `examples.enabled: true`;
    - un README con la guía rápida de marca blanca;
    - ADRs sobre:
      - el stack;
      - el autorizador OIDC;
      - la KB con S3 Vectors;
      - los eventos y canales;
      - la extracción sin comparación de nombres;
    - `docs/events.md`;
    - `make demo`.
  - **Tests:** synth con el ejemplo activo e inactivo.
  - **Demo:** con el ejemplo activo, un documento rechazado aparece en los logs de la Lambda de
    ejemplo.
  - **Hecho:** `make demo` hace el recorrido local sin AWS. ADRs 0001 a 0006 en `docs/adr/`.
## Batch 4 (remediación)
- [x] **WP7:** tokens del portal en memoria; `npm audit` en Synth y `make portal-audit`; llave KMS
  opcional del bucket de CI; bucket del portal versionado, `portal.writer_role_arns` y
  `portal.api_host` opcionales. MFA queda en `optional` (solo recomendación en el README).
- [x] **T021 (logo):** subida con botón (contrato, backend, portal, simulación y tests).
- [x] **T020:** el borrado de un tipo se rechaza (409) con documentos `PROCESSING` y tests de ids
  inválidos.
- [x] **T018:** política de recursos opcional del secreto y runbook de rotación.
- [x] **T009:** filtro defensivo de la KB y tope de 4000 caracteres por pasaje.
- [x] **T029:** retención 30/90/7 días fijada con tests; sin versionado en el bucket de documentos.
- [x] **Cuota:** `_quota_limit` ya no falla con un valor no numérico.
- **Pendiente (sin aceptación registrada):** T001, T009, T020, T021, T027 y T029 siguen abiertos.
