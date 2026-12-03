// SPDX-License-Identifier: Apache-2.0
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { MESSAGES, type Language, type MessageKey } from "./messages";

type Params = Record<string, string | number>;

interface I18n {
  lang: Language;
  setLang: (lang: Language) => void;
  /** Language of the branding, used only while the user has not chosen one. */
  setDefault: (lang: Language) => void;
  t: (key: MessageKey, params?: Params) => string;
}

const KEY = "docval:lang";
const I18nContext = createContext<I18n | null>(null);

export function format(lang: Language, key: MessageKey, params: Params = {}): string {
  return MESSAGES[lang][key].replace(/\{(\w+)\}/g, (_, name: string) => String(params[name] ?? `{${name}}`));
}

export function I18nProvider({ children, initial = "es" }: { children: ReactNode; initial?: Language }) {
  const stored = window.localStorage.getItem(KEY);
  const [lang, setLangState] = useState<Language>(stored === "en" || stored === "es" ? stored : initial);
  const setLang = useCallback((next: Language) => {
    window.localStorage.setItem(KEY, next);
    document.documentElement.lang = next;
    setLangState(next);
  }, []);
  const setDefault = useCallback((next: Language) => {
    if (!window.localStorage.getItem(KEY)) setLangState(next);
  }, []);
  const value = useMemo<I18n>(
    () => ({ lang, setLang, setDefault, t: (key, params) => format(lang, key, params) }),
    [lang, setLang, setDefault],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18n {
  const value = useContext(I18nContext);
  if (!value) throw new Error("useI18n must be used inside <I18nProvider>");
  return value;
}
