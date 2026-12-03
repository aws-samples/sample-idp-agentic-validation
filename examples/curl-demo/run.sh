#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# doc-validator con curl: una solicitud de crédito de una pyme, 7 documentos en UNA llamada.
#
#   API_URL=https://<api-id>.execute-api.us-east-1.amazonaws.com/v1 \
#   AUTH0_DOMAIN=<tenant>.us.auth0.com AUTH0_AUDIENCE=https://api.example \
#   AUTH0_CLIENT_ID=... AUTH0_CLIENT_SECRET=... \
#   ./examples/curl-demo/run.sh
#
# Requisitos: curl, jq, los PDF de `make demo-files` y el catálogo de `make demo-seed`.
# Solo datos sintéticos. El secreto se lee del entorno y nunca se imprime.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
FILES="$HERE/files"
POLL_SECONDS=3
TIMEOUT_SECONDS=600

die() { echo "ERROR: $*" >&2; exit 1; }
for var in API_URL AUTH0_DOMAIN AUTH0_AUDIENCE AUTH0_CLIENT_ID AUTH0_CLIENT_SECRET; do
  [[ -n "${!var:-}" ]] || die "falta la variable de entorno $var"
done
command -v jq >/dev/null || die "falta jq"
[[ -d "$FILES" ]] || die "faltan los PDF: ejecute make demo-files"
API_URL="${API_URL%/}"
step() { printf '\n\033[1m%s\033[0m\n' "$*"; }

# --- 1. Token de servicio (client credentials) -------------------------------------------------
step "1. Token de Auth0 (client credentials)"
TOKEN=$(curl -sS --fail-with-body "https://$AUTH0_DOMAIN/oauth/token" \
  -H 'Content-Type: application/json' \
  -d "$(jq -n --arg id "$AUTH0_CLIENT_ID" --arg secret "$AUTH0_CLIENT_SECRET" --arg aud "$AUTH0_AUDIENCE" \
        '{client_id: $id, client_secret: $secret, audience: $aud, grant_type: "client_credentials"}')" \
  | jq -r .access_token)
[[ "$TOKEN" != "null" && -n "$TOKEN" ]] || die "Auth0 no entregó un token"
echo "token: ${TOKEN:0:16}… (${#TOKEN} caracteres)"
api() { curl -sS --fail-with-body -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' "$@"; }

# --- 2. Una solicitud con 7 documentos ---------------------------------------------------------
# archivo|documentId|tipo pedido|etiqueta
DOCS=(
  "01-extracto-mayo.pdf|DOC-01|ACCOUNT_STATEMENT|Extracto bancario de mayo"
  "02-informe-auditoria.pdf|DOC-02|AUDIT_REPORT|Informe de auditoría 2025"
  "03-hoja-en-blanco.pdf|DOC-03|ACCOUNT_STATEMENT|Extracto bancario de junio"
  "04-foto-gato.pdf|DOC-04|AUDIT_REPORT|Informe de auditoría 2024"
  "05-meme.pdf|DOC-05|ACCOUNT_STATEMENT|Extracto bancario de abril"
  "06-minuta-junta.pdf|DOC-06|ACCOUNT_STATEMENT|Extracto bancario de marzo"
  "07-registro-proveedor-vacio.pdf|DOC-07|SUPPLIER_REGISTRATION|Registro de proveedor"
)
REQUEST_ID="PYME-$(date +%Y%m%d-%H%M%S)"
BODY=$(printf '%s\n' "${DOCS[@]}" | jq -R -s --arg ref "CREDITO-PYME-001" '
  {externalReference: $ref,
   documents: [split("\n")[] | select(length > 0) | split("|")
               | {documentId: .[1], documentType: .[2], label: .[3]}]}')

step "2. PUT /requests/$REQUEST_ID  (7 documentos en una sola llamada)"
echo "$BODY" | jq -c '.documents[] | {documentId, documentType}'
CREATED=$(api -X PUT "$API_URL/requests/$REQUEST_ID" -d "$BODY")
echo "respuesta: status=$(jq -r .status <<<"$CREATED"), $(jq '.documents | length' <<<"$CREATED") formularios de subida (vencen en 15 min)"

# --- 3. Subida directa a S3, en paralelo (sin el token de la API) ------------------------------
step "3. Subida de los 7 PDF a S3 en paralelo (formulario POST presigned; S3 aplica maxBytes)"
# Primero todos los `fields` en orden y el archivo al final, en la parte `file`. S3 responde 204.
for entry in "${DOCS[@]}"; do
  IFS='|' read -r file doc_id _ _ <<<"$entry"
  upload=$(jq -c --arg id "$doc_id" '.documents[] | select(.documentId == $id) | .upload' <<<"$CREATED")
  form=()
  while IFS= read -r f; do form+=(--form-string "$f"); done < <(jq -r '.fields | to_entries[] | "\(.key)=\(.value)"' <<<"$upload")
  ( curl -sS --fail -X POST "${form[@]}" -F "file=@$FILES/$file;type=application/pdf" "$(jq -r .url <<<"$upload")" \
      && echo "  ↑ $doc_id  $file" ) &
done
wait

# --- 4. Rechazos en vivo (antes del submit) ----------------------------------------------------
step "4. Rechazos en vivo: FastGate (segundos) y cribado con IA (10 a 20 s)"
show_table() {
  jq -r '.documents[] | [.documentId, .documentType, .outcome, (.reason // "-"),
          (.detail.decidedBy // "-"), (.message // "")] | @tsv' <<<"$1" \
    | awk -F'\t' 'BEGIN { printf "  %-7s %-22s %-13s %-13s %-10s %s\n", "doc", "tipo pedido", "resultado", "motivo", "decidido", "mensaje" }
                  { printf "  %-7s %-22s %-13s %-13s %-10s %s\n", $1, $2, $3, $4, $5, $6 }'
}
deadline=$((SECONDS + TIMEOUT_SECONDS))
while :; do
  STATE=$(api "$API_URL/requests/$REQUEST_ID")
  waiting=$(jq '[.documents[] | select(.processingState == "PENDING_UPLOAD" or .liveCheckPending)] | length' <<<"$STATE")
  [[ "$waiting" == 0 ]] && break
  (( SECONDS < deadline )) || die "tiempo agotado esperando las revisiones en vivo"
  echo "  … $waiting documento(s) todavía en revisión"
  sleep "$POLL_SECONDS"
done
show_table "$STATE"

# --- 5. Validación completa --------------------------------------------------------------------
step "5. POST /requests/$REQUEST_ID/submit"
SUBMITTED=$(api -X POST "$API_URL/requests/$REQUEST_ID/submit")
echo "status=$(jq -r .status <<<"$SUBMITTED"), tiempo estimado: ~$(jq -r .estimatedCompletionSeconds <<<"$SUBMITTED") s"
started=$SECONDS
while :; do
  STATE=$(api "$API_URL/requests/$REQUEST_ID")
  [[ "$(jq -r .status <<<"$STATE")" == "COMPLETED" ]] && break
  (( SECONDS < deadline )) || die "tiempo agotado esperando COMPLETED"
  echo "  … procesando ($((SECONDS - started)) s)"
  sleep 10
done

# --- 6. Resultado ----------------------------------------------------------------------------
step "6. Resultado ($((SECONDS - started)) s después del submit)"
show_table "$STATE"
echo
jq -r '.summary | "  resumen: \(.approved) aprobados · \(.rejected) rechazados · \(.needsReview) en revisión · \(.pending) pendientes"' <<<"$STATE"

step "Extracción de DOC-02 (informe de auditoría)"
jq '.documents[] | select(.documentId == "DOC-02") | {detectedType: .detail.detectedType, typeConfidence: .detail.typeConfidence, extraction}' <<<"$STATE"

step "Eventos publicados en el bus (log de auditoría)"
echo "  aws logs tail /aws/events/<prefix>-idp-audit --since 30m --format short | grep $REQUEST_ID"
echo "$STATE" > "$HERE/last-result.json"
echo "  JSON completo: $HERE/last-result.json"
