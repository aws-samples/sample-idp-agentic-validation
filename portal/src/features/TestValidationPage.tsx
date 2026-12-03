// SPDX-License-Identifier: Apache-2.0
// "Probar validación": the same multi-document flow as an external system, against
// /admin/test/requests/* (the service routes with the admin as owner).
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { DocumentState, RequestState } from "../api/types";
import { uploadFile } from "../api/upload";
import { useI18n } from "../i18n/I18nProvider";
import { errorText, useApi } from "../services";
import { useDocumentTypes } from "./DocumentTypesPage";

interface Picked {
  id: string;
  file: File;
  type: string;
}

export const polling = { liveMs: 2000, processingMs: 4000 };

const newRequestId = () => `TEST-${Date.now().toString(36).toUpperCase()}`;

export function pollInterval(state: RequestState | undefined): number | false {
  if (!state || state.status === "COMPLETED") return false;
  if (state.status === "PROCESSING") return polling.processingMs;
  const waiting = state.documents.some((d) => d.processingState === "PENDING_UPLOAD" || d.liveCheckPending);
  return waiting ? polling.liveMs : false;
}

export function TestValidationPage() {
  const api = useApi();
  const { t, lang } = useI18n();
  const types = useDocumentTypes();
  const [picked, setPicked] = useState<Picked[]>([]);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const state = useQuery({
    queryKey: ["test-request", requestId],
    queryFn: () => api.getTestRequest(requestId!),
    enabled: !!requestId,
    refetchInterval: (q) => pollInterval(q.state.data),
  });

  const create = useMutation({
    mutationFn: async () => {
      setError(null);
      const id = newRequestId();
      const created = await api.createTestRequest(id, {
        documents: picked.map((p) => ({ documentId: p.id, documentType: p.type, label: p.file.name.slice(0, 80) })),
      });
      setRequestId(id);
      for (const [i, doc] of created.documents.entries()) {
        await uploadFile(doc.upload, picked[i].file);
      }
      await state.refetch();
    },
    onError: setError,
  });
  const resubmit = useMutation({
    mutationFn: async ({ doc, file }: { doc: DocumentState; file: File }) => {
      const upload = await api.putTestDocument(requestId!, doc.documentId, doc.documentType);
      await uploadFile(upload.upload, file);
      await state.refetch();
    },
    onError: setError,
  });
  const submit = useMutation({
    mutationFn: () => api.submitTestRequest(requestId!),
    onSuccess: () => state.refetch(),
    onError: setError,
  });

  const firstType = types.data?.[0]?.id ?? "";
  const reset = () => {
    setPicked([]);
    setRequestId(null);
    setError(null);
  };
  if (types.data && types.data.length === 0) return <p className="muted">{t("test.noTypes")}</p>;

  const req = state.data;
  // Submit only when every document is uploaded and its live check finished (else the API: 409)
  const settled = !!req && req.documents.every((d) => d.processingState !== "PENDING_UPLOAD" && !d.liveCheckPending);
  return (
    <section>
      <h1>{t("test.title")}</h1>
      <p className="muted">{t("test.help")}</p>
      {!requestId && (
        <div className="card form">
          <label className="button">
            {t("test.pick")}
            <input
              type="file"
              className="hidden"
              multiple
              accept="application/pdf,.pdf"
              onChange={(e) =>
                setPicked(
                  Array.from(e.target.files ?? [])
                    .slice(0, 20)
                    .map((file, i) => ({ id: `DOC-${String(i + 1).padStart(2, "0")}`, file, type: firstType })),
                )
              }
            />
          </label>
          {picked.map((p, i) => (
            <div key={p.id} className="row">
              <span>{p.file.name}</span>
              <select
                aria-label={`${t("test.type")} ${p.file.name}`}
                value={p.type}
                onChange={(e) => setPicked(picked.map((q, j) => (j === i ? { ...q, type: e.target.value } : q)))}
              >
                {types.data?.map((type) => (
                  <option key={type.id} value={type.id}>
                    {type.labels[lang]}
                  </option>
                ))}
              </select>
            </div>
          ))}
          <button type="button" className="primary" disabled={!picked.length || create.isPending} onClick={() => create.mutate()}>
            {t("test.create")}
          </button>
        </div>
      )}
      {error !== null && <p role="alert" className="error">{errorText(error, t)}</p>}
      {req && (
        <div className="card">
          <div className="row between">
            <strong>{t("test.status", { status: req.status })}</strong>
            <span>{t("test.summary", { ...req.summary })}</span>
          </div>
          {req.estimatedCompletionSeconds != null && req.status === "PROCESSING" && (
            <p>{t("test.estimated", { n: req.estimatedCompletionSeconds })}</p>
          )}
          <ul className="list">
            {req.documents.map((doc) => (
              <DocumentRow
                key={doc.documentId}
                doc={doc}
                canResubmit={req.status === "CREATED" && doc.outcome === "REJECTED"}
                onResubmit={(file) => resubmit.mutate({ doc, file })}
              />
            ))}
          </ul>
          <div className="row">
            {req.status === "CREATED" && (
              <button type="button" className="primary" disabled={!settled || submit.isPending} onClick={() => submit.mutate()}>
                {t("test.submit")}
              </button>
            )}
            <button type="button" onClick={reset}>
              {t("test.reset")}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

function DocumentRow({
  doc,
  canResubmit,
  onResubmit,
}: {
  doc: DocumentState;
  canResubmit: boolean;
  onResubmit: (file: File) => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <li className={`doc outcome-${doc.outcome.toLowerCase()}`}>
      <div className="row between">
        <span>
          <strong>{doc.label ?? doc.documentId}</strong> · {doc.documentType}
        </span>
        <span className="badge" data-outcome={doc.outcome}>
          {doc.liveCheckPending ? t("test.liveCheck") : doc.outcomeLabel}
        </span>
      </div>
      {doc.message && <p>{doc.message}</p>}
      {doc.extraction?.summary && <p className="muted">{doc.extraction.summary}</p>}
      <div className="row">
        {canResubmit && (
          <label className="button">
            {t("test.resubmit")}
            <input type="file" className="hidden" accept="application/pdf,.pdf" onChange={(e) => e.target.files?.[0] && onResubmit(e.target.files[0])} />
          </label>
        )}
        {doc.detail && (
          <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
            {t("test.details")}
          </button>
        )}
      </div>
      {open && <pre aria-label={`json ${doc.documentId}`}>{JSON.stringify({ detail: doc.detail, extraction: doc.extraction }, null, 2)}</pre>}
    </li>
  );
}
