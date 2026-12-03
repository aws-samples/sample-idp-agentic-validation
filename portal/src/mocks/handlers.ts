// SPDX-License-Identifier: Apache-2.0
// Simulated admin API (development and tests). In memory, synthetic data only.
// FastGate is simulated by file name: "blank"/"blanco"/"blanca" → BLANK, "meme" → NOT_DOCUMENT (after the
// screening), "otro"/"wrong" → WRONG_TYPE after the submit; anything else is approved.
import { http, HttpResponse } from "msw";
import { MOCK_TOKEN_PREFIX } from "../auth/mockAuth";
import type {
  AuthSettings,
  BrandingSettings,
  DocumentState,
  DocumentType,
  NotificationSettings,
  RequestState,
  Sample,
} from "../api/types";

export const API = "/api";
export const S3 = "https://mock-s3.local";
export const mockTiming = { fastGateMs: 50, screenMs: 50, processingMs: 100 };

interface MockDoc {
  state: DocumentState;
  /** Text used to simulate the verdict: the label (first upload) and the file content. */
  hint?: string;
  resubmitted?: boolean;
}
interface MockRequest {
  meta: Omit<RequestState, "documents" | "summary">;
  docs: MockDoc[];
}

const now = () => new Date().toISOString();

const SAMPLE_TYPES: DocumentType[] = [
  {
    id: "AUDIT_REPORT",
    labels: { es: "Informe de auditoría", en: "Audit report" },
    description: { es: "Informe de un auditor independiente.", en: "Independent auditor's report." },
    indicators: ["opinión del auditor", "período auditado"],
    allowsMultiple: false,
    acceptedAlternatives: [],
    extractionFields: [{ name: "opinion", description: "Tipo de opinión", type: "string" }],
  },
  {
    id: "MEETING_MINUTES",
    labels: { es: "Minuta de sesión", en: "Meeting minutes" },
    description: { es: "Acta de una reunión.", en: "Record of a meeting." },
    indicators: ["asistentes", "acuerdos"],
    allowsMultiple: true,
    acceptedAlternatives: [],
    extractionFields: [{ name: "attendees", description: "Asistentes", type: "list" }],
  },
];

export const db = {
  types: [] as DocumentType[],
  samples: new Map<string, Sample[]>(),
  uploads: new Map<string, string>(), // S3 key → content
  auth: { config: null, hasSecret: false, testClientId: null, allowedIssuers: [] } as AuthSettings,
  notifications: { channels: [], routes: {} } as NotificationSettings,
  branding: { name: "Document Validator", primaryColor: "#2563eb", defaultLanguage: "es" } as BrandingSettings,
  requests: new Map<string, MockRequest>(),
  kbPending: false,
};

export function resetDb(withTypes = true) {
  db.types = withTypes ? structuredClone(SAMPLE_TYPES) : [];
  db.samples.clear();
  db.uploads.clear();
  db.auth = { config: null, hasSecret: false, testClientId: null, allowedIssuers: [] };
  db.notifications = { channels: [], routes: {} };
  db.branding = { name: "Document Validator", primaryColor: "#2563eb", defaultLanguage: "es" };
  db.requests.clear();
  db.kbPending = false;
}
resetDb();

const error = (status: number, code: string, message: string) =>
  HttpResponse.json({ error: { code, message } }, { status });

function authorized(request: Request): boolean {
  return (request.headers.get("Authorization") ?? "").startsWith(`Bearer ${MOCK_TOKEN_PREFIX}`);
}

const expiresAt = () => new Date(Date.now() + 900_000).toISOString();
/** Presigned PUT: admin sample and logo uploads. */
const putUpload = (key: string, contentType = "application/pdf", maxBytes = 20 * 1024 * 1024) => ({
  url: `${S3}/${key}`,
  method: "PUT" as const,
  headers: { "Content-Type": contentType },
  expiresAt: expiresAt(),
  maxBytes,
});
const LOGO_STAGING = "branding/pending/logo";
const MOCK_LOGO = "/branding/logo-0123456789abcdef.png";
/** Presigned POST form: documents of a request. */
export const MOCK_MAX_UPLOAD_BYTES = 100 * 1024 * 1024;
const postUpload = (key: string) => ({
  url: S3,
  method: "POST" as const,
  fields: { "Content-Type": "application/pdf", key },
  expiresAt: expiresAt(),
  maxBytes: MOCK_MAX_UPLOAD_BYTES,
});

function summary(docs: MockDoc[]) {
  const count = (o: string) => docs.filter((d) => d.state.outcome === o).length;
  return { total: docs.length, approved: count("APPROVED"), rejected: count("REJECTED"),
           needsReview: count("NEEDS_REVIEW"), pending: count("PENDING") };  // prettier-ignore
}

const view = (r: MockRequest): RequestState => ({ ...r.meta, documents: r.docs.map((d) => d.state), summary: summary(r.docs) });

function setResult(doc: MockDoc, outcome: "APPROVED" | "REJECTED", reason: string | null, message: string, decidedBy: "FAST_GATE" | "AGENT") {
  doc.state = {
    ...doc.state,
    processingState: "COMPLETED",
    outcome,
    outcomeLabel: outcome === "APPROVED" ? "Aprobado" : "Rechazado",
    isValid: outcome === "APPROVED",
    reason: reason as DocumentState["reason"],
    message,
    liveCheckPending: false,
    updatedAt: now(),
    detail: { status: outcome === "APPROVED" ? "VALID" : reason === "WRONG_TYPE" ? "INVALID_WRONG_TYPE" : "INVALID_NO_CONTENT",
              reasons: [], blankPages: [], flags: [], decidedBy, typeConfidence: 0.92 },  // prettier-ignore
    extraction:
      outcome === "APPROVED"
        ? { subjects: [{ name: "Ana Ruiz Torres", role: "auditora", confidence: 0.9 }],
            addresses: [{ text: "Calle Sol 12, Villa Sol", confidence: 0.8 }],
            organizations: [{ name: "Cooperativa Monte Verde", confidence: 0.85 }],
            dates: [], amounts: [], fields: {}, summary: "Documento sintético de ejemplo." }  // prettier-ignore
        : null,
  };
}

function onUploaded(doc: MockDoc, content: string) {
  const name = `${doc.resubmitted ? "" : (doc.state.label ?? "")} ${content.slice(0, 300)}`.toLowerCase();
  doc.hint = name;
  setTimeout(() => {
    if (/blank|blanc/.test(name)) {
      setResult(doc, "REJECTED", "BLANK_PAGE", "El documento está en blanco.", "FAST_GATE");
      return;
    }
    doc.state = { ...doc.state, processingState: "UPLOADED", liveCheckPending: true, uploadedAt: now(), updatedAt: now() };
    setTimeout(() => {
      if (name.includes("meme")) {
        setResult(doc, "REJECTED", "NOT_DOCUMENT", "El archivo es una imagen que no corresponde a un documento.", "AGENT");
      } else {
        doc.state = { ...doc.state, liveCheckPending: false };
      }
    }, mockTiming.screenMs);
  }, mockTiming.fastGateMs);
}

function newDoc(documentId: string, documentType: string, label: string | null = null): MockDoc {
  return {
    state: { documentId, documentType, label, processingState: "PENDING_UPLOAD", outcome: "PENDING", outcomeLabel: "Pendiente",
             isValid: null, reason: null, message: null, uploadedAt: null, updatedAt: now(), liveCheckPending: false,
             detail: null, extraction: null },  // prettier-ignore
  };
}

export const handlers = [
  http.all(`${API}/*`, ({ request }) => (authorized(request) ? undefined : HttpResponse.json({ message: "Unauthorized" }, { status: 401 }))),

  http.get(`${API}/admin/document-types`, () => HttpResponse.json({ types: db.types })),
  http.put(`${API}/admin/document-types/:typeId`, async ({ request, params }) => {
    const body = (await request.json()) as DocumentType;
    if (body.id !== params.typeId) return error(400, "VALIDATION_ERROR", "id");
    const unknown = (body.acceptedAlternatives ?? []).filter((a) => !db.types.some((t) => t.id === a));
    if (unknown.length) return error(400, "VALIDATION_ERROR", "Datos inválidos.");
    db.types = [...db.types.filter((t) => t.id !== body.id), body];
    return HttpResponse.json(body);
  }),
  http.delete(`${API}/admin/document-types/:typeId`, ({ params }) => {
    if (db.types.some((t) => (t.acceptedAlternatives ?? []).includes(String(params.typeId)))) {
      return error(409, "CONFLICT", "Ya existe con otros datos.");
    }
    db.types = db.types.filter((t) => t.id !== params.typeId);
    db.samples.delete(String(params.typeId));
    return HttpResponse.json({ deleted: params.typeId, ingestion: "STARTED" });
  }),
  http.get(`${API}/admin/document-types/:typeId/samples`, ({ params }) =>
    HttpResponse.json({ samples: db.samples.get(String(params.typeId)) ?? [] }),
  ),
  http.post(`${API}/admin/document-types/:typeId/samples`, async ({ request, params }) => {
    const body = (await request.json()) as { files: { name: string; kind: "TEMPLATE" | "EXAMPLE"; size: number }[] };
    const files = body.files.map((f) => {
      const name = f.name.split("/").pop()!.replace(/[^A-Za-z0-9._-]/g, "_");
      const key = `samples/${params.typeId}/${f.kind}/${name}`;
      return { name: f.name, key, kind: f.kind, upload: putUpload(key) };
    });
    return HttpResponse.json({ files });
  }),
  http.delete(`${API}/admin/document-types/:typeId/samples`, ({ request, params }) => {
    const key = new URL(request.url).searchParams.get("key");
    const list = db.samples.get(String(params.typeId)) ?? [];
    db.samples.set(String(params.typeId), list.filter((s) => s.key !== key));
    return HttpResponse.json({ deleted: key });
  }),
  http.post(`${API}/admin/document-types/:typeId/samples/commit`, ({ params }) => {
    const prefix = `samples/${params.typeId}/`;
    const list: Sample[] = [...db.uploads.keys()]
      .filter((k) => k.startsWith(prefix))
      .map((key) => ({ key, kind: key.split("/")[2] as Sample["kind"], name: key.split("/").pop()!, size: 1, lastModified: now() }));
    db.samples.set(String(params.typeId), list);
    db.kbPending = true;
    return HttpResponse.json({
      samples: list.length,
      fingerprints: list.filter((s) => s.kind === "TEMPLATE").map((s) => `${params.typeId}/${s.name}`),
      failures: [],
      ingestion: "STARTED",
    });
  }),
  http.get(`${API}/admin/knowledge-base/status`, () => {
    const status = db.kbPending ? "IN_PROGRESS" : "COMPLETE";
    db.kbPending = false;
    return HttpResponse.json({ enabled: true, pendingSync: false, jobs: [{ id: "job-1", status, startedAt: now(), updatedAt: now() }] });
  }),

  http.get(`${API}/admin/settings/auth`, () => HttpResponse.json(db.auth)),
  http.put(`${API}/admin/settings/auth`, async ({ request }) => {
    const body = (await request.json()) as { config: AuthSettings["config"]; secret?: { clientId: string; clientSecret: string }; clearSecret?: boolean };
    db.auth = {
      config: body.config,
      hasSecret: body.secret ? true : body.clearSecret ? false : db.auth.hasSecret,
      testClientId: body.secret ? body.secret.clientId : body.clearSecret ? null : db.auth.testClientId,
      allowedIssuers: db.auth.allowedIssuers,
    };
    return HttpResponse.json(db.auth); // like the real API: the secret is never returned
  }),
  http.post(`${API}/admin/settings/auth/test`, () => {
    if (!db.auth.config) return HttpResponse.json({ ok: false, step: "config" });
    if (!db.auth.hasSecret) return HttpResponse.json({ ok: false, step: "secret" });
    return HttpResponse.json({ ok: true, provider: (db.auth.config as { provider: string }).provider, clientId: db.auth.testClientId });
  }),
  http.get(`${API}/admin/settings/notifications`, () => HttpResponse.json(db.notifications)),
  http.put(`${API}/admin/settings/notifications`, async ({ request }) => {
    db.notifications = (await request.json()) as NotificationSettings;
    return HttpResponse.json(db.notifications);
  }),
  http.get(`${API}/admin/settings/notifications/patterns`, () =>
    HttpResponse.json({
      eventBusName: "docval-dev-idp-events",
      detailTypes: ["idp.document.approved", "idp.document.rejected", "idp.document.needs_review", "idp.request.completed", "idp.request.failed"],
      patterns: Object.fromEntries((db.notifications.channels ?? []).map((c) => [c, { source: ["docval"], detail: { channels: [c] } }])),
    }),
  ),
  http.get(`${API}/admin/settings/branding`, () => HttpResponse.json(db.branding)),
  http.put(`${API}/admin/settings/branding`, async ({ request }) => {
    const body = (await request.json()) as BrandingSettings;
    db.branding = { ...body, logoUrl: db.branding.logoUrl }; // the logo only changes through its routes
    return HttpResponse.json(db.branding);
  }),
  http.post(`${API}/admin/settings/branding/logo`, async ({ request }) => {
    const body = (await request.json()) as { contentType: string; size: number };
    return HttpResponse.json({ upload: putUpload(LOGO_STAGING, body.contentType, 512 * 1024) });
  }),
  http.post(`${API}/admin/settings/branding/logo/commit`, () => {
    if (!db.uploads.has(LOGO_STAGING)) return error(404, "NOT_FOUND", "No encontrado.");
    db.uploads.delete(LOGO_STAGING);
    db.branding = { ...db.branding, logoUrl: MOCK_LOGO };
    return HttpResponse.json(db.branding);
  }),
  http.delete(`${API}/admin/settings/branding/logo`, () => {
    db.branding = { ...db.branding, logoUrl: null };
    return HttpResponse.json(db.branding);
  }),

  // --- "Probar validación" -------------------------------------------------------------
  http.put(`${API}/admin/test/requests/:requestId`, async ({ request, params }) => {
    const body = (await request.json()) as { documents: { documentId: string; documentType: string; label?: string | null }[] };
    const id = String(params.requestId);
    // The portal generates the request id, so the quota case is triggered by a file name.
    if (body.documents.some((d) => d.label === "QUOTA-FULL.pdf")) {
      return error(429, "QUOTA_EXCEEDED", "Se alcanzó el límite diario de documentos. Inténtalo de nuevo mañana (UTC).");
    }
    db.requests.set(id, {
      meta: { requestId: id, status: "CREATED", createdAt: now(), updatedAt: now(), externalReference: null, estimatedCompletionSeconds: null },
      docs: body.documents.map((d) => newDoc(d.documentId, d.documentType, d.label ?? null)),
    });
    return HttpResponse.json(
      { requestId: id, status: "CREATED", createdAt: now(),
        documents: body.documents.map((d) => ({ documentId: d.documentId, documentType: d.documentType,
                                               upload: postUpload(`requests/${id}/${d.documentId}.pdf`) })) },  // prettier-ignore
      { status: 201 },
    );
  }),
  http.get(`${API}/admin/test/requests/:requestId`, ({ params }) => {
    const r = db.requests.get(String(params.requestId));
    return r ? HttpResponse.json(view(r)) : error(404, "NOT_FOUND", "No existe.");
  }),
  http.put(`${API}/admin/test/requests/:requestId/documents/:documentId`, async ({ request, params }) => {
    const r = db.requests.get(String(params.requestId));
    const body = (await request.json()) as { documentType: string };
    if (!r) return error(404, "NOT_FOUND", "No existe.");
    const i = r.docs.findIndex((d) => d.state.documentId === params.documentId);
    const doc = newDoc(String(params.documentId), body.documentType, r.docs[i]?.state.label ?? null);
    doc.resubmitted = true;
    if (i >= 0) r.docs[i] = doc;
    else r.docs.push(doc);
    return HttpResponse.json({ documentId: params.documentId, documentType: body.documentType,
                               upload: postUpload(`requests/${params.requestId}/${params.documentId}.pdf`) });  // prettier-ignore
  }),
  http.post(`${API}/admin/test/requests/:requestId/submit`, ({ params }) => {
    const r = db.requests.get(String(params.requestId));
    if (!r) return error(404, "NOT_FOUND", "No existe.");
    if (r.docs.some((d) => d.state.processingState === "PENDING_UPLOAD")) {
      return error(409, "NOT_UPLOADED", "Faltan documentos por subir o por terminar de analizar.");
    }
    r.meta = { ...r.meta, status: "PROCESSING", submittedAt: now(), estimatedCompletionSeconds: 20 };
    setTimeout(() => {
      for (const doc of r.docs) {
        if (doc.state.outcome !== "PENDING") continue;
        if (/otro|wrong/.test(doc.hint ?? "")) {
          setResult(doc, "REJECTED", "WRONG_TYPE", "El documento no corresponde al tipo solicitado.", "AGENT");
        } else {
          setResult(doc, "APPROVED", null, "El documento es válido.", "AGENT");
        }
      }
      r.meta = { ...r.meta, status: "COMPLETED", completedAt: now() };
    }, mockTiming.processingMs);
    return HttpResponse.json(view(r), { status: 202 });
  }),

  // --- S3 -----------------------------------------------------------------------------
  // Presigned PUT (admin samples)
  http.put(`${S3}/*`, async ({ request }) => {
    const key = new URL(request.url).pathname.slice(1);
    db.uploads.set(key, await request.text());
    return new HttpResponse(null, { status: 200 });
  }),
  // Presigned POST form (documents): fields (key) + file part; S3 answers 204
  http.post(S3, async ({ request }) => {
    const form = await request.formData();
    const key = String(form.get("key"));
    const content = await (form.get("file") as File).text();
    db.uploads.set(key, content);
    const match = /^requests\/([^/]+)\/([^/]+)\.pdf$/.exec(key);
    if (match) {
      const doc = db.requests.get(match[1])?.docs.find((d) => d.state.documentId === match[2]);
      if (doc) onUploaded(doc, content);
    }
    return new HttpResponse(null, { status: 204 });
  }),
];
