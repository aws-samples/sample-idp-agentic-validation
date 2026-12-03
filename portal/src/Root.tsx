// SPDX-License-Identifier: Apache-2.0
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useMemo } from "react";
import { App } from "./App";
import { createApiClient } from "./api/client";
import { AuthProvider } from "./auth/AuthProvider";
import { createCognitoAuthenticator } from "./auth/cognito";
import { createMockAuthenticator } from "./auth/mockAuth";
import type { Authenticator } from "./auth/types";
import type { PortalConfig } from "./config";
import { I18nProvider } from "./i18n/I18nProvider";
import { ApiProvider } from "./services";

export function Root({
  config,
  authenticator: injected,
  queryClient: injectedClient,
}: {
  config: PortalConfig;
  authenticator?: Authenticator;
  queryClient?: QueryClient;
}) {
  const authenticator = useMemo(
    () =>
      injected ?? (config.useMocks ? createMockAuthenticator() : createCognitoAuthenticator(config.cognito)),
    [config, injected],
  );
  const api = useMemo(
    () => createApiClient({ baseUrl: config.apiUrl, getToken: () => authenticator.getToken() }),
    [config.apiUrl, authenticator],
  );
  const queryClient = useMemo(
    () =>
      injectedClient ??
      new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } } }),
    [injectedClient],
  );
  return (
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <AuthProvider authenticator={authenticator}>
          <ApiProvider api={api}>
            <App />
          </ApiProvider>
        </AuthProvider>
      </I18nProvider>
    </QueryClientProvider>
  );
}
