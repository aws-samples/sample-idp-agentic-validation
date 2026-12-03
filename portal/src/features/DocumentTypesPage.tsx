// SPDX-License-Identifier: Apache-2.0
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { DocumentType, ExtractionField } from "../api/types";
import { useI18n } from "../i18n/I18nProvider";
import { errorText, useApi } from "../services";

const FIELD_TYPES = ["string", "number", "date", "boolean", "list"] as const;

export const emptyType = (): DocumentType => ({
  id: "",
  labels: { es: "", en: "" },
  description: { es: "", en: "" },
  indicators: [],
  allowsMultiple: false,
  acceptedAlternatives: [],
  extractionFields: [],
});

export function useDocumentTypes() {
  const api = useApi();
  return useQuery({ queryKey: ["types"], queryFn: async () => (await api.listTypes()).types });
}

export function DocumentTypesPage() {
  const api = useApi();
  const { t, lang } = useI18n();
  const client = useQueryClient();
  const types = useDocumentTypes();
  const [editing, setEditing] = useState<DocumentType | null>(null);
  const remove = useMutation({
    mutationFn: api.deleteType,
    onSuccess: () => client.invalidateQueries({ queryKey: ["types"] }),
  });

  if (editing) {
    return <TypeForm initial={editing} all={types.data ?? []} onClose={() => setEditing(null)} />;
  }
  return (
    <section>
      <div className="row between">
        <h1>{t("types.title")}</h1>
        <button type="button" className="primary" onClick={() => setEditing(emptyType())}>
          {t("common.new")}
        </button>
      </div>
      {remove.error && <p role="alert" className="error">{errorText(remove.error, t)}</p>}
      {types.data?.length === 0 && <p className="muted">{t("types.empty")}</p>}
      <ul className="list">
        {types.data?.map((type) => (
          <li key={type.id} className="card row between">
            <div>
              <strong>{type.labels[lang]}</strong> <code>{type.id}</code>
              <div className="muted">{type.description[lang]}</div>
              {(type.extractionFields ?? []).length > 0 && (
                <div className="muted">{(type.extractionFields ?? []).map((f) => f.name).join(", ")}</div>
              )}
            </div>
            <div className="row">
              <button type="button" onClick={() => setEditing(type)}>
                {t("common.edit")}
              </button>
              <button
                type="button"
                className="danger"
                onClick={() => window.confirm(t("types.confirmDelete", { id: type.id })) && remove.mutate(type.id)}
              >
                {t("common.delete")}
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

function TypeForm({ initial, all, onClose }: { initial: DocumentType; all: DocumentType[]; onClose: () => void }) {
  const api = useApi();
  const { t } = useI18n();
  const client = useQueryClient();
  const isNew = initial.id === "";
  const [type, setType] = useState<DocumentType>(initial);
  const [indicators, setIndicators] = useState((initial.indicators ?? []).join("\n"));
  const save = useMutation({
    mutationFn: () =>
      api.putType({ ...type, indicators: indicators.split("\n").map((s) => s.trim()).filter(Boolean) }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["types"] });
      onClose();
    },
  });
  const fields = type.extractionFields ?? [];
  const setField = (i: number, patch: Partial<ExtractionField>) =>
    setType({ ...type, extractionFields: fields.map((f, j) => (j === i ? { ...f, ...patch } : f)) });
  const others = all.filter((o) => o.id !== type.id);

  return (
    <form
      className="card form"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <label>
        {t("types.id")}
        <input
          required
          pattern="[A-Z][A-Z0-9_]{1,63}"
          value={type.id}
          disabled={!isNew}
          onChange={(e) => setType({ ...type, id: e.target.value.toUpperCase() })}
        />
      </label>
      <div className="grid2">
        <label>
          {t("types.labelEs")}
          <input required value={type.labels.es} onChange={(e) => setType({ ...type, labels: { ...type.labels, es: e.target.value } })} />
        </label>
        <label>
          {t("types.labelEn")}
          <input required value={type.labels.en} onChange={(e) => setType({ ...type, labels: { ...type.labels, en: e.target.value } })} />
        </label>
        <label>
          {t("types.descriptionEs")}
          <textarea required value={type.description.es} onChange={(e) => setType({ ...type, description: { ...type.description, es: e.target.value } })} />
        </label>
        <label>
          {t("types.descriptionEn")}
          <textarea required value={type.description.en} onChange={(e) => setType({ ...type, description: { ...type.description, en: e.target.value } })} />
        </label>
      </div>
      <label>
        {t("types.indicators")}
        <textarea required rows={4} value={indicators} onChange={(e) => setIndicators(e.target.value)} />
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={type.allowsMultiple ?? false}
          onChange={(e) => setType({ ...type, allowsMultiple: e.target.checked })}
        />
        {t("types.allowsMultiple")}
      </label>
      {others.length > 0 && (
        <fieldset>
          <legend>{t("types.alternatives")}</legend>
          {others.map((o) => (
            <label key={o.id} className="check">
              <input
                type="checkbox"
                checked={(type.acceptedAlternatives ?? []).includes(o.id)}
                onChange={(e) =>
                  setType({
                    ...type,
                    acceptedAlternatives: e.target.checked
                      ? [...(type.acceptedAlternatives ?? []), o.id]
                      : (type.acceptedAlternatives ?? []).filter((id) => id !== o.id),
                  })
                }
              />
              {o.id}
            </label>
          ))}
        </fieldset>
      )}
      <fieldset>
        <legend>{t("types.fields")}</legend>
        {fields.map((f, i) => (
          <div key={i} className="row">
            <input aria-label={t("types.fieldName")} placeholder={t("types.fieldName")} required pattern="[a-z][a-zA-Z0-9]{0,39}" value={f.name} onChange={(e) => setField(i, { name: e.target.value })} />
            <input aria-label={t("types.fieldDescription")} placeholder={t("types.fieldDescription")} required minLength={3} value={f.description} onChange={(e) => setField(i, { description: e.target.value })} />
            <select aria-label={t("types.fieldType")} value={f.type ?? "string"} onChange={(e) => setField(i, { type: e.target.value as ExtractionField["type"] })}>
              {FIELD_TYPES.map((ft) => (
                <option key={ft}>{ft}</option>
              ))}
            </select>
            <button type="button" onClick={() => setType({ ...type, extractionFields: fields.filter((_, j) => j !== i) })}>
              {t("common.remove")}
            </button>
          </div>
        ))}
        <button type="button" onClick={() => setType({ ...type, extractionFields: [...fields, { name: "", description: "", type: "string" }] })}>
          {t("common.add")}
        </button>
      </fieldset>
      {save.error && <p role="alert" className="error">{errorText(save.error, t)}</p>}
      <div className="row">
        <button type="submit" className="primary" disabled={save.isPending}>
          {t("common.save")}
        </button>
        <button type="button" onClick={onClose}>
          {t("common.cancel")}
        </button>
      </div>
    </form>
  );
}
