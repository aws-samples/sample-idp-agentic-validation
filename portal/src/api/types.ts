// SPDX-License-Identifier: Apache-2.0
// Contract types (generated from docs/api/openapi.yaml with `npm run gen:api`).
import type { components } from "./schema";

type S = components["schemas"];

export type DocumentType = S["DocumentType"];
export type ExtractionField = S["ExtractionField"];
export type SampleKind = S["SampleKind"];
export type Sample = S["Sample"];
export type Upload = S["Upload"];
export type PostUpload = S["PostUpload"];
export type DocumentUpload = S["DocumentUpload"];
export type CreateRequestBody = S["CreateRequestBody"];
export type CreateRequestResponse = S["CreateRequestResponse"];
export type RequestState = S["RequestState"];
export type DocumentState = S["DocumentState"];
export type ServiceAuthConfig = S["ServiceAuthConfig"];
export type AuthSettings = S["AuthSettings"];
export type NotificationSettings = S["NotificationSettings"];
export type BrandingSettings = S["BrandingSettings"];
export type LogoUploadBody = S["LogoUploadBody"];
export type LogoUploadResponse = S["LogoUploadResponse"];
export type ApiErrorBody = S["Error"];
export type IngestionState = S["IngestionState"];

export type RouteKey = keyof NonNullable<NotificationSettings["routes"]>;
export const ROUTE_KEYS: RouteKey[] = [
  "approved",
  "rejected",
  "needs_review",
  "request_completed",
  "request_failed",
];

export interface SampleUpload {
  name: string;
  key: string;
  kind: SampleKind;
  upload: Upload;
}

export interface CommitResult {
  samples: number;
  fingerprints: string[];
  failures: { key: string; error: string }[];
  ingestion: IngestionState;
}

export interface KbStatus {
  enabled: boolean;
  pendingSync: boolean;
  jobs: { id: string; status: string; startedAt: string; updatedAt: string }[];
}

export interface AuthTestResult {
  ok: boolean;
  step?: "config" | "secret" | "token" | "verify";
  provider?: string;
  clientId?: string;
  error?: string;
}

export interface EventPatterns {
  eventBusName: string;
  detailTypes: string[];
  patterns: Record<string, unknown>;
}

export interface AuthSettingsBody {
  config: ServiceAuthConfig;
  secret?: { clientId: string; clientSecret: string } | null;
  clearSecret?: boolean;
}
