// SPDX-License-Identifier: Apache-2.0
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useAuth } from "./auth/AuthProvider";
import { ADMIN_GROUP } from "./auth/types";
import { AuthSettingsPage } from "./features/AuthSettingsPage";
import { BrandingPage } from "./features/BrandingPage";
import { DocumentTypesPage } from "./features/DocumentTypesPage";
import { NotificationsPage } from "./features/NotificationsPage";
import { SamplesPage } from "./features/SamplesPage";
import { TestValidationPage } from "./features/TestValidationPage";
import { useI18n } from "./i18n/I18nProvider";
import type { MessageKey } from "./i18n/messages";
import { useApi } from "./services";
import { BrandMark } from "./features/BrandMark";
import { DEFAULT_BRANDING, applyBranding, cachedBranding } from "./theme";

const PAGES = {
  types: { label: "nav.types", Page: DocumentTypesPage },
  samples: { label: "nav.samples", Page: SamplesPage },
  auth: { label: "nav.auth", Page: AuthSettingsPage },
  notifications: { label: "nav.notifications", Page: NotificationsPage },
  branding: { label: "nav.branding", Page: BrandingPage },
  test: { label: "nav.test", Page: TestValidationPage },
} satisfies Record<string, { label: MessageKey; Page: () => React.JSX.Element }>;
type PageId = keyof typeof PAGES;

export function App() {
  const { state, signIn } = useAuth();
  const { t } = useI18n();
  if (state.status === "loading") return <p className="center">{t("app.loading")}</p>;
  if (state.status === "signedOut") {
    // Before the login the API cannot be read: the brand of the last session is shown
    const brand = cachedBranding();
    return (
      <main className="center card login">
        <BrandMark name={brand?.name || DEFAULT_BRANDING.name} logoUrl={brand?.logoUrl} />
        <h1>{t("auth.title")}</h1>
        <p>{t("auth.subtitle")}</p>
        {state.error && <p role="alert" className="error">{t(state.error)}</p>}
        <button type="button" className="primary" onClick={() => void signIn()}>
          {t("auth.signIn")}
        </button>
      </main>
    );
  }
  if (!state.user.groups.includes(ADMIN_GROUP)) {
    return <SignedInShell page={null} />;
  }
  return <SignedInShell page="types" />;
}

function SignedInShell({ page: initial }: { page: PageId | null }) {
  const api = useApi();
  const { state, signOut } = useAuth();
  const { t, lang, setLang, setDefault } = useI18n();
  const [page, setPage] = useState<PageId | null>(initial);
  const branding = useQuery({ queryKey: ["branding"], queryFn: api.getBranding, enabled: initial !== null });

  useEffect(() => {
    const b = branding.data;
    if (!b) return;
    applyBranding(b);
    if (b.defaultLanguage) setDefault(b.defaultLanguage);
  }, [branding.data, setDefault]);

  const brand = branding.data ?? cachedBranding();
  const name = brand?.name || DEFAULT_BRANDING.name;
  const user = state.status === "signedIn" ? state.user.name : "";
  const Current = page ? PAGES[page].Page : null;
  return (
    <div className="shell">
      <header className="topbar">
        <BrandMark name={name} logoUrl={brand?.logoUrl} />
        <div className="row">
          <label className="inline">
            {t("common.language")}
            <select value={lang} onChange={(e) => setLang(e.target.value as "es" | "en")}>
              <option value="es">Español</option>
              <option value="en">English</option>
            </select>
          </label>
          <span className="muted">{user}</span>
          <button type="button" onClick={() => void signOut()}>
            {t("auth.signOut")}
          </button>
        </div>
      </header>
      {Current === null ? (
        <p role="alert" className="error center">{t("auth.forbidden")}</p>
      ) : (
        <div className="layout">
          <nav aria-label="main">
            {(Object.keys(PAGES) as PageId[]).map((id) => (
              <button
                type="button"
                key={id}
                className={id === page ? "nav active" : "nav"}
                aria-current={id === page ? "page" : undefined}
                onClick={() => setPage(id)}
              >
                {t(PAGES[id].label)}
              </button>
            ))}
          </nav>
          <main className="content">
            <Current />
          </main>
        </div>
      )}
    </div>
  );
}
