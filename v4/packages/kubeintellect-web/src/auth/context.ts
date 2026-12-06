import { createContext, useContext } from "react";

export interface AuthValue {
  role: string;
  key: string | null;
  /** The server has no API keys at all. */
  open: boolean;
  signOut(): void;
}

export const AuthContext = createContext<AuthValue | null>(null);

export function useAuth(): AuthValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth outside AuthGate");
  return value;
}
