import { useQueryClient } from "@tanstack/react-query";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { api, ApiError, setCsrfToken, setUnauthenticatedHandler } from "../lib/api";
import type { Session, User } from "../lib/types";

type AuthState =
  | { status: "loading" }
  | { status: "anonymous"; reason?: "expired" | "unreachable" }
  | { status: "authenticated"; user: User };

interface AuthApi {
  state: AuthState;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  retry: () => void;
}

const AuthContext = createContext<AuthApi | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const queryClient = useQueryClient();

  const adopt = useCallback((session: Session) => {
    setCsrfToken(session.csrf_token);
    setState({ status: "authenticated", user: session.user });
  }, []);

  const drop = useCallback(
    (reason?: "expired" | "unreachable") => {
      setCsrfToken("");
      // Aucune donnée d'un compte ne doit rester en mémoire pour le suivant.
      queryClient.clear();
      setState({ status: "anonymous", reason });
    },
    [queryClient],
  );

  useEffect(() => {
    let cancelled = false;
    api
      .me()
      .then((session) => !cancelled && adopt(session))
      .catch((error: unknown) => {
        if (cancelled) return;
        const unreachable = !(error instanceof ApiError) || error.status === 0 || error.status >= 500;
        drop(unreachable ? "unreachable" : undefined);
      });
    return () => {
      cancelled = true;
    };
  }, [adopt, drop, attempt]);

  useEffect(() => {
    setUnauthenticatedHandler(() => drop("expired"));
    return () => setUnauthenticatedHandler(null);
  }, [drop]);

  const value = useMemo<AuthApi>(
    () => ({
      state,
      login: async (email, password) => adopt(await api.login(email, password)),
      logout: async () => {
        try {
          await api.logout();
        } finally {
          drop();
        }
      },
      retry: () => {
        setState({ status: "loading" });
        setAttempt((n) => n + 1);
      },
    }),
    [state, adopt, drop],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthApi {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth doit être utilisé sous AuthProvider");
  return context;
}

/** Utilisateur connecté. À n'appeler que sous la mise en page authentifiée. */
export function useUser(): User {
  const { state } = useAuth();
  if (state.status !== "authenticated") throw new Error("Aucun utilisateur connecté");
  return state.user;
}
