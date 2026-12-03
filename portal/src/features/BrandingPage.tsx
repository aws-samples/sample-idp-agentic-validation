// SPDX-License-Identifier: Apache-2.0
// Branding with a live preview: the draft recolors only the preview (scoped CSS variables)
// until it is saved; then it applies to the whole portal.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { BrandingSettings } from "../api/types";
import { MAX_LOGO_BYTES, UploadError, isLogoType, uploadFile, type LogoType } from "../api/upload";
import { useI18n } from "../i18n/I18nProvider";
import { errorText, useApi } from "../services";
import { DEFAULT_BRANDING, HEX_RE, contrastRatio, themeVars } from "../theme";
import { BrandMark } from "./BrandMark";

const SWATCHES = ["#2563eb", "#0f766e", "#16a34a", "#9333ea", "#dc2626", "#ea580c", "#0f172a"];

export function BrandingPage() {
  const api = useApi();
  const { t } = useI18n();
  const client = useQueryClient();
  const branding = useQuery({ queryKey: ["branding"], queryFn: api.getBranding });
  const [draft, setDraft] = useState<BrandingSettings>({});
  const [hex, setHex] = useState(DEFAULT_BRANDING.primaryColor);
  useEffect(() => {
    if (!branding.data) return;
    setDraft(branding.data);
    setHex(branding.data.primaryColor ?? DEFAULT_BRANDING.primaryColor);
  }, [branding.data]);

  const save = useMutation({
    // The logo is not part of the form: it changes only through the upload and remove buttons
    mutationFn: () =>
      api.putBranding({ name: draft.name, primaryColor: draft.primaryColor, defaultLanguage: draft.defaultLanguage }),
    onSuccess: (data) => client.setQueryData(["branding"], data),
  });
  const fileInput = useRef<HTMLInputElement>(null);
  const [logoProblem, setLogoProblem] = useState<string | null>(null);
  const logo = useMutation({
    mutationFn: async (file: File) => {
      const { upload } = await api.createLogoUpload({ contentType: file.type as LogoType, size: file.size });
      await uploadFile(upload, file);
      return api.commitLogo();
    },
    onSuccess: (data) => {
      setLogoProblem(null);
      setDraft((d) => ({ ...d, logoUrl: data.logoUrl }));
      client.setQueryData(["branding"], (old: BrandingSettings | undefined) => ({ ...old, logoUrl: data.logoUrl }));
    },
  });
  const removeLogo = useMutation({
    mutationFn: api.deleteLogo,
    onSuccess: () => {
      setDraft((d) => ({ ...d, logoUrl: null }));
      client.setQueryData(["branding"], (old: BrandingSettings | undefined) => ({ ...old, logoUrl: null }));
    },
  });
  const pickLogo = (file: File | undefined) => {
    if (fileInput.current) fileInput.current.value = "";
    if (!file) return;
    logo.reset();
    if (!isLogoType(file.type)) return setLogoProblem(t("branding.logoBadType"));
    if (file.size > MAX_LOGO_BYTES) return setLogoProblem(t("branding.logoTooLarge"));
    setLogoProblem(null);
    logo.mutate(file);
  };
  const logoError = logoProblem ?? (logo.error ? (logo.error instanceof UploadError ? t("upload.failed") : errorText(logo.error, t)) : null);
  const setColor = (value: string) => {
    setHex(value);
    if (HEX_RE.test(value)) setDraft({ ...draft, primaryColor: value.toLowerCase() });
  };
  const color = draft.primaryColor ?? DEFAULT_BRANDING.primaryColor;
  const hexValid = HEX_RE.test(hex);
  const lowContrast = Math.max(contrastRatio(color, "#ffffff"), contrastRatio(color, "#111827")) < 4.5;
  const name = draft.name || DEFAULT_BRANDING.name;

  return (
    <section>
      <h1>{t("branding.title")}</h1>
      <p className="muted">{t("branding.help")}</p>
      <div className="branding">
        <form
          className="card form"
          onSubmit={(e) => {
            e.preventDefault();
            if (hexValid) save.mutate();
          }}
        >
          <label>
            {t("branding.name")}
            <input required maxLength={60} value={draft.name ?? ""} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
          </label>
          <fieldset className="plain">
            <legend>{t("branding.logo")}</legend>
            <div className="row wrap">
              <input
                ref={fileInput}
                type="file"
                hidden
                aria-label={t("branding.logoUpload")}
                accept="image/png,image/jpeg,image/webp"
                onChange={(e) => pickLogo(e.target.files?.[0])}
              />
              <button type="button" disabled={logo.isPending} onClick={() => fileInput.current?.click()}>
                {t("branding.logoUpload")}
              </button>
              {draft.logoUrl && (
                <button type="button" disabled={removeLogo.isPending} onClick={() => removeLogo.mutate()}>
                  {t("branding.logoRemove")}
                </button>
              )}
            </div>
            <span className="hint">{t("branding.logoHint")}</span>
            {logoError && <span role="alert" className="error">{logoError}</span>}
          </fieldset>
          <fieldset className="plain">
            <legend>{t("branding.primaryColor")}</legend>
            <div className="row wrap">
              <input
                type="color"
                className="swatch-input"
                aria-label={t("branding.primaryColor")}
                value={color}
                onChange={(e) => setColor(e.target.value)}
              />
              <input
                className="hex"
                aria-label={t("branding.colorHex")}
                aria-invalid={!hexValid}
                value={hex}
                maxLength={7}
                onChange={(e) => setColor(e.target.value.trim())}
              />
              {SWATCHES.map((s) => (
                <button
                  key={s}
                  type="button"
                  className={s === color ? "swatch selected" : "swatch"}
                  style={{ background: s }}
                  aria-label={s}
                  aria-pressed={s === color}
                  onClick={() => setColor(s)}
                />
              ))}
            </div>
            {!hexValid && <span className="error">{t("branding.colorInvalid")}</span>}
            {hexValid && lowContrast && <span className="warning">{t("branding.lowContrast")}</span>}
          </fieldset>
          <label>
            {t("branding.defaultLanguage")}
            <select value={draft.defaultLanguage ?? "es"} onChange={(e) => setDraft({ ...draft, defaultLanguage: e.target.value as "es" | "en" })}>
              <option value="es">Español</option>
              <option value="en">English</option>
            </select>
          </label>
          {save.error && <p role="alert" className="error">{errorText(save.error, t)}</p>}
          <div className="row">
            <button type="submit" className="primary" disabled={save.isPending || !hexValid}>
              {t("common.save")}
            </button>
            <button
              type="button"
              onClick={() => {
                setDraft({ ...DEFAULT_BRANDING, logoUrl: draft.logoUrl }); // the logo has its own buttons
                setHex(DEFAULT_BRANDING.primaryColor);
              }}
            >
              {t("branding.reset")}
            </button>
            {save.isSuccess && (
              <span role="status" className="ok">
                {t("common.saved")}
              </span>
            )}
          </div>
        </form>
        <aside className="card preview" aria-label={t("branding.preview")} style={themeVars(color) as CSSProperties}>
          <span className="hint">{t("branding.preview")}</span>
          <div className="preview-topbar">
            <BrandMark name={name} logoUrl={draft.logoUrl || null} />
          </div>
          <div className="preview-body">
            <span className="nav active">{t("nav.types")}</span>
            <span className="nav">{t("nav.samples")}</span>
            <div className="row">
              <button type="button" className="primary" tabIndex={-1} aria-hidden="true">
                {t("common.save")}
              </button>
              <span className="badge" data-outcome="APPROVED">
                {t("branding.previewApproved")}
              </span>
            </div>
          </div>
        </aside>
      </div>
    </section>
  );
}
