import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

import { en, zh, type MessageKey } from "./messages";

export type Locale = "zh-CN" | "en";
type Vars = Record<string, string | number>;

export function format(locale: Locale, key: MessageKey, vars?: Vars): string {
  const table = locale === "en" ? en : zh;
  let s: string = table[key];
  if (vars) for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(String(v));
  return s;
}

interface I18n {
  locale: Locale;
  t: (key: MessageKey, vars?: Vars) => string;
  toggle: () => void;
  dateTime: (iso: string | null) => string;
  number: (n: number) => string;
}

const Ctx = createContext<I18n | null>(null);

function initial(): Locale {
  const saved = sessionStorage.getItem("omniocr.locale");
  if (saved === "en" || saved === "zh-CN") return saved;
  return navigator.language.toLowerCase().startsWith("zh") ? "zh-CN" : "en";
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocale] = useState<Locale>(initial);
  const toggle = useCallback(() => {
    setLocale((l) => {
      const next = l === "en" ? "zh-CN" : "en";
      sessionStorage.setItem("omniocr.locale", next);
      document.documentElement.lang = next;
      return next;
    });
  }, []);
  const value = useMemo<I18n>(() => {
    const dt = new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "medium" });
    const nf = new Intl.NumberFormat(locale);
    return {
      locale,
      t: (key, vars) => format(locale, key, vars),
      toggle,
      // Server timestamps are UTC; naive ISO strings are interpreted as UTC, never as local time.
      dateTime: (iso) => (iso ? dt.format(new Date(/[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`)) : "—"),
      number: (n) => nf.format(n),
    };
  }, [locale, toggle]);
  document.documentElement.lang = locale;
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n(): I18n {
  const v = useContext(Ctx);
  if (!v) throw new Error("I18nProvider missing");
  return v;
}

export function hasKey(key: string): key is MessageKey {
  return key in zh;
}
