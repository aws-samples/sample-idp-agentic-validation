// SPDX-License-Identifier: Apache-2.0
// Runtime configuration (/config.json). `make portal` writes it from the stack outputs, so the
// same build serves any deployment (white label): nothing environment-specific is compiled in.

export interface PortalConfig {
  /** API base URL, e.g. https://abc123.execute-api.us-east-1.amazonaws.com/v1 */
  apiUrl: string;
  /** true: simulated API and login (development and tests only). */
  useMocks: boolean;
  cognito: { userPoolId: string; clientId: string; domain: string };
}

export const EMPTY_CONFIG: PortalConfig = {
  apiUrl: "/api",
  useMocks: true,
  cognito: { userPoolId: "", clientId: "", domain: "" },
};

export async function loadConfig(): Promise<PortalConfig> {
  const res = await fetch(`${import.meta.env.BASE_URL}config.json`, { cache: "no-store" });
  if (!res.ok) throw new Error(`config.json: ${res.status}`);
  const raw = (await res.json()) as Partial<PortalConfig>;
  return { ...EMPTY_CONFIG, ...raw, cognito: { ...EMPTY_CONFIG.cognito, ...raw.cognito } };
}
