import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

import { assertSession, sessionGeneration, clearSession, get, onSessionCleared, setToken } from "./api/client";
import type { Me } from "./api/types";

interface SessionCtx {
  me: Me | null;
  ended: boolean;
  login: (key: string) => Promise<void>;
  logout: () => void;
  /** Display hint from GET /me; the server authorizes every effect again. */
  can: (permission: string) => boolean;
}

const Ctx = createContext<SessionCtx | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [ended, setEnded] = useState(false);
  useEffect(
    () =>
      onSessionCleared(() => {
        setMe((prev) => {
          if (prev) setEnded(true);
          return null;
        });
      }),
    [],
  );
  const login = useCallback(async (key: string) => {
    setToken(key.trim());
    const expected = sessionGeneration();
    try {
      const { data } = await get<Me>("/api/v1/me");
      assertSession(expected);
      setEnded(false);
      setMe(data);
    } catch (e) {
      if (sessionGeneration() === expected) setToken(null);
      throw e;
    }
  }, []);
  const logout = useCallback(() => {
    setMe(null);
    setEnded(false);
    clearSession();
  }, []);
  const can = useCallback(
    (permission: string) => !!me && me.permissions.includes(permission),
    [me],
  );
  return <Ctx.Provider value={{ me, ended, login, logout, can }}>{children}</Ctx.Provider>;
}

export function useSession(): SessionCtx {
  const v = useContext(Ctx);
  if (!v) throw new Error("SessionProvider missing");
  return v;
}
