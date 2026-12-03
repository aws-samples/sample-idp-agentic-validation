// SPDX-License-Identifier: Apache-2.0
import type { MessageKey } from "../i18n/messages";

export interface AuthUser {
  /** Display name (email or user name). */
  name: string;
  /** Groups (claim cognito:groups). Only to decide what the UI shows: the API authorizes. */
  groups: string[];
}

export interface Authenticator {
  init(): Promise<AuthUser | null>;
  signIn(): Promise<AuthUser | null>;
  signOut(): Promise<void>;
  /** Current JWT for the Authorization header, or null without a session. */
  getToken(): Promise<string | null>;
}

export class AuthError extends Error {
  readonly key: MessageKey;

  constructor(key: MessageKey) {
    super(key);
    this.name = "AuthError";
    this.key = key;
  }
}

export const ADMIN_GROUP = "admins";

export function groupsFromClaims(claims: Record<string, unknown>): string[] {
  const raw = claims["cognito:groups"];
  if (Array.isArray(raw)) return raw.filter((g): g is string => typeof g === "string");
  return typeof raw === "string" && raw ? [raw] : [];
}
