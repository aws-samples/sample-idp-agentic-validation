<!-- SPDX-License-Identifier: Apache-2.0 -->
# ADR 0003: Knowledge Base con S3 Vectors y muestras por tipo

**Estado:** aceptado

## Contexto

Quien despliega define sus propios tipos de documento, por ejemplo una auditoría o una minuta. El
agente necesita saber cómo se ve cada tipo. FastGate, por su parte, necesita saber cómo se ve cada
formulario vacío.

## Decisión

- **Subida de muestras.** El portal sube carpetas de muestras a
  `s3://<prefix>-samples-<account>/samples/{typeId}/{TEMPLATE|EXAMPLE}/`. Las subcarpetas
  `templates`/`plantillas` y `examples`/`ejemplos` definen la clase de cada archivo.
- **Commit** (`POST /admin/document-types/{id}/samples/commit`):
  1. escribe un `.metadata.json` por muestra, con `documentType` y `kind`;
  2. genera las huellas de las muestras `TEMPLATE` en `fingerprints/{typeId}.json`, que usa la
     capa L1 de FastGate;
  3. inicia la ingesta de la KB. Si ya hay una en curso, queda «en cola» y la ruta de estado la
     inicia cuando termina la actual.
- **Knowledge Base:** la KB de Bedrock usa como vector store S3 Vectors, en lugar de OpenSearch
  Serverless, porque no tiene costo fijo. Los embeddings son Titan Text v2 de 1024 dimensiones, y
  `documentType` es un metadato filtrable.
- **Uso en el agente:** la herramienta `search_document_types(query, document_type)` consulta la
  KB. Si la KB falla o todavía no tiene muestras, usa el catálogo como respaldo
  (`FallbackKnowledge`).

## Consecuencias

- **Sin plantillas todavía:** mientras no se hayan subido plantillas, la capa L1 no aplica y el
  agente revisa los formularios vacíos. El resto de FastGate, que no usa IA, funciona igual.
- **Gate del pipeline:** valida cada muestra del entorno. Una plantilla tiene que salir como
  `EMPTY_FORM` y un ejemplo tiene que pasar FastGate.
- **Scans en la KB:** el parser por defecto de la KB solo indexa texto nativo. Una muestra
  escaneada aporta su huella, porque FastGate le hace OCR, pero aporta poco texto a la KB.
