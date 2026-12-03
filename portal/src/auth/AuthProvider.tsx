// SPDX-License-Identifier: Apache-2.0
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { MessageKey } from "../i18n/messages";
import { AuthError, type Authenticator, type AuthUser } from "./types";

type AuthState =
  | { status: "loading" }
  | { status: "signedOut"; error?: MessageKey }
  | { status: "signedIn"; user: AuthUser };

interface AuthContextValue {
  state: AuthState;
  signIn: () => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);
const keyOf = (error: unknown): MessageKey => (error instanceof AuthError ? error.key : "auth.failed");

export function AuthProvider({ authenticator, children }: { authenticator: Authenticator; children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });

  useEffect(() => {
    let active = true;
    authenticator
      .init()
      .then((user) => active && setState(user ? { status: "signedIn", user } : { status: "signedOut" }))
      .catch((error: unknown) => active && setState({ status: "signedOut", error: keyOf(error) }));
    return () => {
      active = false;
    };
  }, [authenticator]);

  const signIn = useCallback(async () => {
    try {
      const user = await authenticator.signIn();
      if (user) setState({ status: "signedIn", user });
    } catch (error) {
      setState({ status: "signedOut", error: keyOf(error) });
    }
  }, [authenticator]);

  const signOut = useCallback(async () => {
    await authenticator.signOut();
    setState({ status: "signedOut" });
  }, [authenticator]);

  const value = useMemo(() => ({ state, signIn, signOut }), [state, signIn, signOut]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
