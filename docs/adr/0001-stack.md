<!-- SPDX-License-Identifier: Apache-2.0 -->
# ADR 0001: Stack y estructura

**Estado:** aceptado

## Contexto

`doc-validator` es la versión marca blanca de un validador de documentos que ya funcionaba para
un cliente. Tiene que ser replicable por otros equipos, barato con poco volumen y fácil de leer.

## Decisión

- **IaC:** AWS CDK en Python, con cdk-nag. Un hallazgo sin justificar hace fallar el synth.
- **Backend:** Python 3.12, con un workspace `uv` de tres miembros: `backend`, `infra` y `eval`.
  Usa Pydantic v2, ruff y pytest.
- **Cómputo:** todo serverless y de pago por uso:
  - Lambda en ARM64;
  - Step Functions Standard (Prepare → Map → Finalize);
  - EventBridge;
  - S3;
  - DynamoDB on-demand;
  - Textract solo para el OCR.
- **IA:** Bedrock. El agente usa Claude (Strands) y una Knowledge Base con S3 Vectors. Los IDs de
  modelo se leen siempre de la configuración.
- **Frontend:** un portal admin con React, Vite y TypeScript, servido desde S3 privado y
  CloudFront (OAC). La configuración de cada despliegue se lee en tiempo de ejecución desde
  `/config.json`.
- **Reutilización:** se copia y generaliza el código del proyecto base, sin importarlo.
  - FastGate, el store y los handlers mantienen la lógica calibrada.
  - Se quita todo lo específico del cliente: catálogo, plantillas, prompt y comparación de nombres.

## Consecuencias

- **Lambdas:** hay cuatro paquetes, para que el arranque en frío sea corto donde no hace falta IA.

  | Paquete | Uso |
  |---|---|
  | `api` | API de servicio y workflow |
  | `auth` | Autorizador |
  | `fastgate` | FastGate y API admin |
  | `agent` | Agente |

- **Despliegue:** los pasos son `make preflight`, `make synth`, `make diff` y `make deploy`.
  También se puede usar el pipeline (ADR 0006).
