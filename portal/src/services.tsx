// SPDX-License-Identifier: Apache-2.0
import { createContext, useContext, type ReactNode } from "react";
import type { ApiClient } from "./api/client";
import { ApiError } from "./api/client";
import { UploadError } from "./api/upload";
import type { MessageKey } from "./i18n/messages";

const ApiContext = createContext<ApiClient | null>(null);

export function ApiProvider({ api, children }: { api: ApiClient; children: ReactNode }) {
  return <ApiContext.Provider value={api}>{children}</ApiContext.Provider>;
}

export function useApi(): ApiClient {
  const api = useContext(ApiContext);
  if (!api) throw new Error("useApi must be used inside <ApiProvider>");
  return api;
}

/** Text to show for an error: the API message (already localized) or a generic one. */
export function errorText(error: unknown, t: (key: MessageKey) => string): string {
  if (error instanceof ApiError) {
    const detail = error.details.map((d) => [d.field, d.message].filter(Boolean).join(": ")).join(" · ");
    return detail ? `${error.message} (${detail})` : error.message;
  }
  if (error instanceof UploadError) return t(`upload.${error.code}` as MessageKey);
  return t("common.error");
}
