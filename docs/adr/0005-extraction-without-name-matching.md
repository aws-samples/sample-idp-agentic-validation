<!-- SPDX-License-Identifier: Apache-2.0 -->
# ADR 0005: Extracción sin comparación de nombres

**Estado:** aceptado

## Contexto

El proyecto base comparaba el nombre del documento con el del solicitante. Esa regla era propia
del cliente, por ejemplo por las variantes de los nombres hispanos. Un producto marca blanca no
sabe contra qué comparar.

## Decisión

- **El agente observa y extrae; el código decide.** La decisión depende solo del contenido y del
  tipo:
  1. Si no es un documento → `INVALID_NO_CONTENT` / `NOT_DOCUMENT`.
  2. Si el tipo no está entre los que acepta el campo → `INVALID_WRONG_TYPE` cuando la certeza es
     al menos `min_type_confidence`; si es menor, `NEEDS_REVIEW`.
  3. Si la certeza es baja → `NEEDS_REVIEW`.
  4. En cualquier otro caso → `VALID`.
- **El resultado lleva la extracción en JSON:**
  - `subjects[]`, con nombre, rol y certeza;
  - `addresses[]`, `organizations[]`, `dates[]` y `amounts[]`;
  - `fields{}`: los campos que declara el tipo en el portal;
  - `summary`.
- **Esquema dinámico.** El esquema que recibe el modelo se arma para cada campo:
  `assessment_model(catalog, type)` incluye los `extractionFields` del tipo esperado y de sus
  alternativas aceptadas, cada uno con su tipo de valor.
- **Enmascarado.** Los números largos que aparecen en el texto libre (identificación, cuentas) se
  enmascaran.

## Consecuencias

- Quien consume el resultado hace la comparación que necesite. Tiene todos los datos en
  `GET /requests/{id}`.
- Un cambio en las reglas de decisión no obliga a volver a pagar el modelo. `CachedAssessor`
  cachea la observación, no la decisión.
