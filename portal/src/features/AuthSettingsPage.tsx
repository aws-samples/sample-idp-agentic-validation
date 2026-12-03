// SPDX-License-Identifier: Apache-2.0
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { AuthSettingsBody, AuthTestResult, ServiceAuthConfig } from "../api/types";
import { useI18n } from "../i18n/I18nProvider";
import { errorText, useApi } from "../services";

interface Draft {
  provider: "cognito" | "auth0";
  userPoolId: string;
  allowedClientIds: string;
  tokenDomain: string;
  domain: string;
  audience: string;
  requiredScope: string;
  auth0ClientIds: string;
}

const EMPTY: Draft = {
  provider: "auth0",
  userPoolId: "",
  allowedClientIds: "",
  tokenDomain: "",
  domain: "",
  audience: "",
  requiredScope: "",
  auth0ClientIds: "",
};

export function toConfig(d: Draft): ServiceAuthConfig {
  if (d.provider === "cognito") {
    return {
      provider: "cognito",
      userPoolId: d.userPoolId.trim(),
      allowedClientIds: d.allowedClientIds.split(/\s+/).filter(Boolean),
      requiredScope: d.requiredScope.trim(),
      tokenDomain: d.tokenDomain.trim() || null,
    };
  }
  const ids = d.auth0ClientIds.split(/\s+/).filter(Boolean);
  return {
    provider: "auth0",
    domain: d.domain.trim(),
    audience: d.audience.trim(),
    requiredScope: d.requiredScope.trim(),
    ...(ids.length ? { allowedClientIds: ids } : {}),
  };
}

function fromConfig(c: ServiceAuthConfig | null | undefined): Draft {
  if (!c) return EMPTY;
  if (c.provider === "cognito") {
    return { ...EMPTY, provider: "cognito", userPoolId: c.userPoolId, allowedClientIds: c.allowedClientIds.join("\n"),
             tokenDomain: c.tokenDomain ?? "", requiredScope: c.requiredScope };  // prettier-ignore
  }
  return { ...EMPTY, provider: "auth0", domain: c.domain, audience: c.audience, requiredScope: c.requiredScope,
           auth0ClientIds: (c.allowedClientIds ?? []).join("\n") };  // prettier-ignore
}

export function AuthSettingsPage() {
  const api = useApi();
  const { t } = useI18n();
  const client = useQueryClient();
  const settings = useQuery({ queryKey: ["auth"], queryFn: api.getAuth });
  const [draft, setDraft] = useState<Draft>(EMPTY);
  // The secret is write-only: these fields always start empty and are cleared after saving
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [clearSecret, setClearSecret] = useState(false);
  const [test, setTest] = useState<AuthTestResult | null>(null);

  useEffect(() => {
    if (settings.data) setDraft(fromConfig(settings.data.config as ServiceAuthConfig | null));
  }, [settings.data]);

  const save = useMutation({
    mutationFn: () => {
      const body: AuthSettingsBody = { config: toConfig(draft), clearSecret };
      if (clientId && clientSecret) body.secret = { clientId, clientSecret };
      return api.putAuth(body);
    },
    onSuccess: (data) => {
      client.setQueryData(["auth"], data);
      setClientSecret("");
      setClientId("");
      setClearSecret(false);
      setTest(null);
    },
  });
  const check = useMutation({ mutationFn: api.testAuth, onSuccess: setTest });
  const set = (patch: Partial<Draft>) => setDraft({ ...draft, ...patch });

  return (
    <section>
      <h1>{t("auth.settings.title")}</h1>
      <p className="muted">{t("auth.settings.help")}</p>
      {settings.data && !settings.data.config && <p className="warning">{t("auth.settings.notConfigured")}</p>}
      <p className="muted">
        {settings.data?.allowedIssuers?.length ? t("auth.settings.allowedIssuers") : t("auth.settings.noAllowedIssuers")}
      </p>
      {!!settings.data?.allowedIssuers?.length && (
        <ul aria-label={t("auth.settings.allowedIssuers")}>
          {settings.data.allowedIssuers.map((issuer) => (
            <li key={issuer}>
              <code>{issuer}</code>
            </li>
          ))}
        </ul>
      )}
      <form
        className="card form"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <label>
          {t("auth.settings.provider")}
          <select value={draft.provider} onChange={(e) => set({ provider: e.target.value as Draft["provider"] })}>
            <option value="auth0">{t("auth.settings.auth0")}</option>
            <option value="cognito">{t("auth.settings.cognito")}</option>
          </select>
        </label>
        {draft.provider === "cognito" ? (
          <>
            <label>
              {t("auth.settings.userPoolId")}
              <input required pattern="[a-z]{2}(-[a-z]+)+-\d_[A-Za-z0-9]+" value={draft.userPoolId} onChange={(e) => set({ userPoolId: e.target.value })} />
            </label>
            <label>
              {t("auth.settings.clientIds")}
              <textarea required value={draft.allowedClientIds} onChange={(e) => set({ allowedClientIds: e.target.value })} />
            </label>
            <label>
              {t("auth.settings.tokenDomain")}
              <input value={draft.tokenDomain} placeholder="my-pool.auth.us-east-1.amazoncognito.com" onChange={(e) => set({ tokenDomain: e.target.value })} />
            </label>
          </>
        ) : (
          <>
            <label>
              {t("auth.settings.domain")}
              <input required value={draft.domain} placeholder="my-tenant.us.auth0.com" onChange={(e) => set({ domain: e.target.value })} />
            </label>
            <label>
              {t("auth.settings.audience")}
              <input required value={draft.audience} placeholder="https://api.example.com" onChange={(e) => set({ audience: e.target.value })} />
            </label>
            <label>
              {t("auth.settings.auth0ClientIds")}
              <textarea value={draft.auth0ClientIds} onChange={(e) => set({ auth0ClientIds: e.target.value })} />
            </label>
            {!draft.auth0ClientIds.trim() && <p className="warning">{t("auth.settings.auth0ClientIdsWarning")}</p>}
          </>
        )}
        <label>
          {t("auth.settings.scope")}
          <input required pattern="[A-Za-z0-9._:/\-]{1,128}" value={draft.requiredScope} onChange={(e) => set({ requiredScope: e.target.value })} />
        </label>
        <fieldset>
          <legend>{t("auth.settings.secretTitle")}</legend>
          <p className="muted">{t("auth.settings.secretHelp")}</p>
          <p>
            {settings.data?.hasSecret
              ? t("auth.settings.hasSecret", { id: settings.data.testClientId ?? "" })
              : t("auth.settings.noSecret")}
          </p>
          <div className="grid2">
            <label>
              {t("auth.settings.clientId")}
              <input value={clientId} autoComplete="off" onChange={(e) => setClientId(e.target.value)} />
            </label>
            <label>
              {t("auth.settings.clientSecret")}
              <input type="password" value={clientSecret} autoComplete="new-password" onChange={(e) => setClientSecret(e.target.value)} />
            </label>
          </div>
          {settings.data?.hasSecret && (
            <label className="check">
              <input type="checkbox" checked={clearSecret} onChange={(e) => setClearSecret(e.target.checked)} />
              {t("auth.settings.clearSecret")}
            </label>
          )}
        </fieldset>
        {save.error && <p role="alert" className="error">{errorText(save.error, t)}</p>}
        {save.isSuccess && <p role="status">{t("common.saved")}</p>}
        <div className="row">
          <button type="submit" className="primary" disabled={save.isPending}>
            {t("common.save")}
          </button>
          <button type="button" disabled={check.isPending || !settings.data?.config} onClick={() => check.mutate()}>
            {t("auth.settings.test")}
          </button>
        </div>
        {test && (
          <p role="status" className={test.ok ? "ok" : "error"}>
            {test.ok
              ? t("auth.settings.testOk", { id: test.clientId ?? "" })
              : t("auth.settings.testFail", { step: test.step ?? "?" }) + (test.error ? ` (${test.error})` : "")}
          </p>
        )}
      </form>
    </section>
  );
}
