<!-- SPDX-License-Identifier: Apache-2.0 -->
# ADR 0006: Pipeline con gate de evaluación

**Estado:** aceptado

## Decisión

- **Activación:** con `pipeline.enabled: true`, `make deploy` crea solo el pipeline (CDK Pipelines
  sobre CodePipeline V2, auto-mutable). Los stacks de la solución los despliega el propio pipeline.
- **Fuente:** puede ser un zip en S3, que sube `make pipeline-push`, CodeConnections o
  CodeCommit. La configuración real del entorno se lee de `s3://<ci>/config/<env>.yaml` y nunca
  está en el repo.
- **Synth** corre, en orden:
  1. ruff;
  2. pip-audit;
  3. la generación del dataset;
  4. pytest;
  5. lint y tests del portal;
  6. el empaquetado de las Lambdas;
  7. `cdk synth` con cdk-nag.
- **EvalGate** corre antes del despliegue y bloquea si falla cualquiera de estas condiciones:
  - sobre los negativos genéricos: la detección de documentos sin contenido es menor que
    `eval.primary_threshold`, hay rechazos falsos o se escapa algún archivo ilegible;
  - sobre las muestras del entorno: alguna `TEMPLATE` no sale como `EMPTY_FORM` o alguna `EXAMPLE`
    no pasa FastGate.
- **VerifyAuth** corre después del despliegue:
  - comprueba un 401 sin token y con un token inválido en todas las rutas;
  - si hay un cliente de prueba guardado, comprueba un 200 con un token del IdP configurado.

## Consecuencias

- Un cambio de código que empeore FastGate no llega a desplegarse.
- Una ruta que quede abierta por error se detecta inmediatamente después del despliegue.
