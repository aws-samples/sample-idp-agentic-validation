// SPDX-License-Identifier: Apache-2.0
// Admin API client (docs/api/openapi.yaml). It only needs the base URL and getToken().
import type {
  AuthSettings,
  AuthSettingsBody,
  AuthTestResult,
  BrandingSettings,
  CommitResult,
  CreateRequestBody,
  CreateRequestResponse,
  DocumentType,
  DocumentUpload,
  EventPatterns,
  KbStatus,
  LogoUploadBody,
  LogoUploadResponse,
  NotificationSettings,
  RequestState,
  Sample,
  SampleKind,
  SampleUpload,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: { field?: string; message?: string }[];

  constructor(status: number, code: string, message: string, details: ApiError["details"] = []) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

type Method = "GET" | "PUT" | "POST" | "DELETE";

export function createApiClient({
  baseUrl,
  getToken,
}: {
  baseUrl: string;
  getToken: () => Promise<string | null>;
}) {
  const base = baseUrl.replace(/\/+$/, "");
  const enc = encodeURIComponent;

  async function call<T>(method: Method, path: string, body?: unknown): Promise<T> {
    const token = await getToken();
    if (!token) throw new ApiError(401, "UNAUTHORIZED", "No session");
    const headers: Record<string, string> = { Accept: "application/json", Authorization: `Bearer ${token}` };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let res: Response;
    try {
      res = await fetch(`${base}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new ApiError(0, "NETWORK", "Network error");
    }
    const data: unknown = await res.json().catch(() => null);
    if (!res.ok) {
      const err = (data as { error?: { code?: string; message?: string; details?: ApiError["details"] } })
        ?.error;
      throw new ApiError(res.status, err?.code ?? String(res.status), err?.message ?? res.statusText, err?.details);
    }
    return data as T;
  }

  const t = (id: string) => `/admin/document-types/${enc(id)}`;
  const test = (id: string) => `/admin/test/requests/${enc(id)}`;
  return {
    listTypes: () => call<{ types: DocumentType[] }>("GET", "/admin/document-types"),
    putType: (type: DocumentType) => call<DocumentType>("PUT", t(type.id), type),
    deleteType: (id: string) => call<{ deleted: string }>("DELETE", t(id)),
    listSamples: (id: string) => call<{ samples: Sample[] }>("GET", `${t(id)}/samples`),
    uploadSamples: (id: string, files: { name: string; kind: SampleKind; size: number }[]) =>
      call<{ files: SampleUpload[] }>("POST", `${t(id)}/samples`, { files }),
    deleteSample: (id: string, key: string) =>
      call<{ deleted: string }>("DELETE", `${t(id)}/samples?key=${enc(key)}`),
    commitSamples: (id: string) => call<CommitResult>("POST", `${t(id)}/samples/commit`),
    kbStatus: () => call<KbStatus>("GET", "/admin/knowledge-base/status"),
    getAuth: () => call<AuthSettings>("GET", "/admin/settings/auth"),
    putAuth: (body: AuthSettingsBody) => call<AuthSettings>("PUT", "/admin/settings/auth", body),
    testAuth: () => call<AuthTestResult>("POST", "/admin/settings/auth/test"),
    getNotifications: () => call<NotificationSettings>("GET", "/admin/settings/notifications"),
    putNotifications: (s: NotificationSettings) =>
      call<NotificationSettings>("PUT", "/admin/settings/notifications", s),
    eventPatterns: () => call<EventPatterns>("GET", "/admin/settings/notifications/patterns"),
    getBranding: () => call<BrandingSettings>("GET", "/admin/settings/branding"),
    putBranding: (b: BrandingSettings) => call<BrandingSettings>("PUT", "/admin/settings/branding", b),
    // Logo: presigned PUT to staging, then commit (the server checks the image by content)
    createLogoUpload: (body: LogoUploadBody) =>
      call<LogoUploadResponse>("POST", "/admin/settings/branding/logo", body),
    commitLogo: () => call<BrandingSettings>("POST", "/admin/settings/branding/logo/commit"),
    deleteLogo: () => call<BrandingSettings>("DELETE", "/admin/settings/branding/logo"),
    // "Probar validación": the service routes behind the admin authorizer
    createTestRequest: (id: string, body: CreateRequestBody) =>
      call<CreateRequestResponse>("PUT", test(id), body),
    getTestRequest: (id: string) => call<RequestState>("GET", test(id)),
    putTestDocument: (id: string, documentId: string, documentType: string) =>
      call<DocumentUpload>("PUT", `${test(id)}/documents/${enc(documentId)}`, { documentType }),
    submitTestRequest: (id: string) => call<RequestState>("POST", `${test(id)}/submit`),
  };
}

export type ApiClient = ReturnType<typeof createApiClient>;
