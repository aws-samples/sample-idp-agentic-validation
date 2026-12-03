// SPDX-License-Identifier: Apache-2.0
// Cognito login (Hosted UI) with Authorization Code + PKCE (oidc-client-ts). No own password
// form. Tokens live in memory only (T014): a reload signs in again through the Hosted UI session.
// Only the PKCE state sits in sessionStorage, because it must survive the redirect.
// The ID token is the Bearer.
import { InMemoryWebStorage, UserManager, WebStorageStateStore, type User } from "oidc-client-ts";
import { AuthError, groupsFromClaims, type Authenticator, type AuthUser } from "./types";

export interface CognitoSettings {
  userPoolId: string;
  clientId: string;
  /** Hosted UI domain, e.g. my-prefix.auth.us-east-1.amazoncognito.com */
  domain: string;
}

const toAuthUser = (user: User): AuthUser => ({
  name: String(user.profile.email ?? user.profile["cognito:username"] ?? user.profile.sub),
  groups: groupsFromClaims(user.profile),
});

/** Where the user (and so its tokens) is kept: memory, never a Web Storage. */
export const createUserStore = () => new WebStorageStateStore({ store: new InMemoryWebStorage() });

export function createCognitoAuthenticator(settings: CognitoSettings): Authenticator {
  // Fail-closed: without configuration there is no login and no API call
  if (!settings.userPoolId || !settings.clientId || !settings.domain) {
    const error = new AuthError("auth.notConfigured");
    return {
      init: () => Promise.reject(error),
      signIn: () => Promise.reject(error),
      signOut: () => Promise.resolve(),
      getToken: () => Promise.resolve(null),
    };
  }
  const region = settings.userPoolId.split("_")[0];
  const domain = settings.domain.replace(/^https?:\/\//, "").replace(/\/+$/, "");
  const appUrl = new URL(import.meta.env.BASE_URL, window.location.origin).href;
  const stateStore = new WebStorageStateStore({ store: window.sessionStorage });
  const manager = new UserManager({
    authority: `https://cognito-idp.${region}.amazonaws.com/${settings.userPoolId}`,
    client_id: settings.clientId,
    redirect_uri: appUrl,
    post_logout_redirect_uri: appUrl,
    response_type: "code",
    scope: "openid email",
    userStore: createUserStore(),
    stateStore,
    automaticSilentRenew: true,
  });

  async function currentUser(): Promise<User | null> {
    const user = await manager.getUser();
    if (user && !user.expired) return user;
    if (user?.refresh_token) {
      try {
        return await manager.signinSilent();
      } catch {
        await manager.removeUser();
      }
    }
    return null;
  }

  let initPromise: Promise<AuthUser | null> | null = null;
  return {
    // Memoized: the return from the Hosted UI (?code=&state=) can only be processed once
    init() {
      initPromise ??= (async () => {
        const params = new URLSearchParams(window.location.search);
        if (params.has("code") && params.has("state")) {
          try {
            return toAuthUser(await manager.signinRedirectCallback());
          } catch {
            throw new AuthError("auth.failed");
          } finally {
            window.history.replaceState(null, "", appUrl);
          }
        }
        if (params.has("error")) {
          window.history.replaceState(null, "", appUrl);
          throw new AuthError("auth.cancelled");
        }
        const user = await currentUser();
        return user ? toAuthUser(user) : null;
      })();
      return initPromise;
    },
    async signIn() {
      await manager.signinRedirect();
      return null; // the browser leaves to the Hosted UI
    },
    async signOut() {
      await manager.removeUser();
      const logout = new URL(`https://${domain}/logout`); // Cognito has no end_session_endpoint
      logout.searchParams.set("client_id", settings.clientId);
      logout.searchParams.set("logout_uri", appUrl);
      window.location.assign(logout.href);
    },
    async getToken() {
      const user = await currentUser();
      return user?.id_token ?? null;
    },
  };
}
