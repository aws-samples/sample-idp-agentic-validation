// SPDX-License-Identifier: Apache-2.0
// Simulated login (only with useMocks). The simulated API requires a "mock-jwt:<sub>" token.
import { ADMIN_GROUP, type Authenticator, type AuthUser } from "./types";

export const MOCK_TOKEN_PREFIX = "mock-jwt:";
const KEY = "docval:mock-session";
export const MOCK_USER: AuthUser = { name: "admin.demo@example.com", groups: [ADMIN_GROUP] };

const isSignedIn = () => window.sessionStorage.getItem(KEY) === "1";

export function createMockAuthenticator(groups: string[] = MOCK_USER.groups): Authenticator {
  const user: AuthUser = { ...MOCK_USER, groups };
  return {
    init: async () => (isSignedIn() ? user : null),
    signIn: async () => {
      window.sessionStorage.setItem(KEY, "1");
      return user;
    },
    signOut: async () => window.sessionStorage.removeItem(KEY),
    getToken: async () => (isSignedIn() ? `${MOCK_TOKEN_PREFIX}admin-demo` : null),
  };
}

export function startMockSession(): void {
  window.sessionStorage.setItem(KEY, "1");
}
