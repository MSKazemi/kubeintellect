import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { Button } from "react-aria-components";

import { ApiError } from "../api/client";
import { AuthContext, type AuthValue } from "./context";
import { type Auth, resolveAuth } from "./resolve";
import { SignIn } from "./SignIn";
import { clearKey, readKey, saveKey } from "./session";

export { useAuth } from "./context";

/** Nothing below this renders without a role, and nothing read with a dead key stays on screen. */
export function AuthGate({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [auth, setAuth] = useState<Auth | null>(null);
  const [busy, setBusy] = useState(false);

  const settle = useCallback((result: Auth) => {
    if (result.mode === "signed-in") saveKey(result.key);
    if (result.mode === "signed-out") clearKey();
    setAuth(result);
    setBusy(false);
  }, []);

  const attempt = useCallback(
    (key: string | null) => {
      setBusy(true);
      void resolveAuth(key).then(settle);
    },
    [settle],
  );

  useEffect(() => {
    void resolveAuth(readKey()).then(settle);
  }, [settle]);

  const leave = useCallback(
    (error?: string) => {
      clearKey();
      setAuth({ mode: "signed-out", error });
      queryClient.clear();
    },
    [queryClient],
  );

  useEffect(
    () =>
      queryClient.getQueryCache().subscribe((event) => {
        if (event.type !== "updated" || event.action.type !== "error") return;
        const error: unknown = event.action.error;
        if (error instanceof ApiError && error.status === 401) leave("That key is no longer accepted.");
      }),
    [queryClient, leave],
  );

  const value = useMemo<AuthValue | null>(() => {
    if (auth?.mode !== "open" && auth?.mode !== "signed-in") return null;
    return {
      role: auth.role,
      key: auth.mode === "signed-in" ? auth.key : null,
      open: auth.mode === "open",
      signOut: () => leave(),
    };
  }, [auth, leave]);

  if (!auth) return <p className="p-8 text-muted">Checking access…</p>;
  if (auth.mode === "signed-out") return <SignIn error={auth.error} busy={busy} onSubmit={attempt} />;
  if (auth.mode === "unreachable") {
    return (
      <main className="mx-auto flex max-w-md flex-col gap-4 px-6 py-16">
        <h1 className="text-2xl font-semibold">The server could not be reached.</h1>
        <p className="text-muted">{auth.detail}</p>
        <Button className="button-primary" isDisabled={busy} onPress={() => attempt(readKey())}>
          Try again
        </Button>
      </main>
    );
  }
  return (
    <AuthContext.Provider value={value}>
      {value?.open && (
        <p role="alert" className="bg-attention px-6 py-3 font-semibold text-ink">
          This server has no API keys. Anyone who can reach it has admin access.
        </p>
      )}
      {children}
    </AuthContext.Provider>
  );
}
