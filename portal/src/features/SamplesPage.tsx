// SPDX-License-Identifier: Apache-2.0
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { CommitResult, SampleKind } from "../api/types";
import { UploadError, uploadFile } from "../api/upload";
import { useI18n } from "../i18n/I18nProvider";
import type { MessageKey } from "../i18n/messages";
import { errorText, useApi } from "../services";
import { useDocumentTypes } from "./DocumentTypesPage";
import { kindOf, problemOf, relativePath, type FileProblem } from "./samples";

interface QueueItem {
  file: File;
  path: string;
  kind: SampleKind;
  problem: FileProblem | null;
  progress: number;
  error: MessageKey | null;
}

const KB_POLL_MS = 5000;

export function SamplesPage() {
  const api = useApi();
  const { t, lang } = useI18n();
  const client = useQueryClient();
  const types = useDocumentTypes();
  const [typeId, setTypeId] = useState("");
  const [defaultKind, setDefaultKind] = useState<SampleKind>("EXAMPLE");
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [commit, setCommit] = useState<CommitResult | null>(null);
  const selected = typeId || types.data?.[0]?.id || "";

  const samples = useQuery({
    queryKey: ["samples", selected],
    queryFn: async () => (await api.listSamples(selected)).samples,
    enabled: !!selected,
  });
  const kb = useQuery({
    queryKey: ["kb"],
    queryFn: api.kbStatus,
    refetchInterval: (q) =>
      q.state.data?.pendingSync || q.state.data?.jobs.some((j) => ["STARTING", "IN_PROGRESS"].includes(j.status))
        ? KB_POLL_MS
        : false,
  });

  const pick = (files: FileList | null) => {
    setCommit(null);
    setQueue(
      Array.from(files ?? []).map((file) => {
        const path = relativePath(file);
        return { file, path, kind: kindOf(path, defaultKind), problem: problemOf(file), progress: 0, error: null };
      }),
    );
  };
  const update = (i: number, patch: Partial<QueueItem>) =>
    setQueue((q) => q.map((item, j) => (j === i ? { ...item, ...patch } : item)));

  const upload = useMutation({
    mutationFn: async () => {
      const valid = queue.map((item, i) => ({ item, i })).filter(({ item }) => !item.problem);
      const { files } = await api.uploadSamples(
        selected,
        valid.map(({ item }) => ({ name: item.path, kind: item.kind, size: item.file.size })),
      );
      // one by one: a failed file does not stop the others
      for (const [n, { item, i }] of valid.entries()) {
        try {
          await uploadFile(files[n].upload, item.file, (p) => update(i, { progress: p }));
        } catch (error) {
          update(i, { error: error instanceof UploadError ? (`upload.${error.code}` as MessageKey) : "upload.failed" });
        }
      }
      const result = await api.commitSamples(selected);
      setCommit(result);
      await client.invalidateQueries({ queryKey: ["samples", selected] });
      await client.invalidateQueries({ queryKey: ["kb"] });
    },
  });
  const remove = useMutation({
    mutationFn: (key: string) => api.deleteSample(selected, key),
    onSuccess: () => client.invalidateQueries({ queryKey: ["samples", selected] }),
  });
  const ready = queue.filter((q) => !q.problem).length;
  const kbState = !kb.data
    ? ""
    : !kb.data.enabled
      ? t("samples.kbDisabled")
      : kb.data.pendingSync
        ? t("samples.kbPending")
        : (kb.data.jobs[0]?.status ?? "—");

  return (
    <section>
      <h1>{t("samples.title")}</h1>
      <p className="muted">{t("samples.help")}</p>
      <div className="card form">
        <div className="grid2">
          <label>
            {t("samples.type")}
            <select value={selected} onChange={(e) => setTypeId(e.target.value)}>
              {types.data?.map((type) => (
                <option key={type.id} value={type.id}>
                  {type.labels[lang]} ({type.id})
                </option>
              ))}
            </select>
          </label>
          <label>
            {t("samples.defaultKind")}
            <select value={defaultKind} onChange={(e) => setDefaultKind(e.target.value as SampleKind)}>
              <option value="EXAMPLE">{t("kind.EXAMPLE")}</option>
              <option value="TEMPLATE">{t("kind.TEMPLATE")}</option>
            </select>
          </label>
        </div>
        <div className="row">
          <label className="button">
            {t("samples.folder")}
            <input
              type="file"
              className="hidden"
              multiple
              // @ts-expect-error: webkitdirectory is not in the React types (all browsers support it)
              webkitdirectory=""
              onChange={(e) => pick(e.target.files)}
            />
          </label>
          <label className="button">
            {t("samples.files")}
            <input type="file" className="hidden" multiple accept="application/pdf,.pdf" onChange={(e) => pick(e.target.files)} />
          </label>
        </div>
        {queue.length > 0 && (
          <table>
            <tbody>
              {queue.map((item, i) => (
                <tr key={item.path}>
                  <td>{item.path}</td>
                  <td>
                    <select
                      aria-label={item.path}
                      value={item.kind}
                      disabled={!!item.problem || upload.isPending}
                      onChange={(e) => update(i, { kind: e.target.value as SampleKind })}
                    >
                      <option value="EXAMPLE">{t("kind.EXAMPLE")}</option>
                      <option value="TEMPLATE">{t("kind.TEMPLATE")}</option>
                    </select>
                  </td>
                  <td>
                    {item.problem ? (
                      <span className="error">{t(item.problem)}</span>
                    ) : item.error ? (
                      <span className="error">{t(item.error)}</span>
                    ) : item.progress >= 1 ? (
                      t("upload.done")
                    ) : (
                      <progress max={1} value={item.progress} aria-label={`${t("upload.pending")} ${item.path}`} />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {upload.error && <p role="alert" className="error">{errorText(upload.error, t)}</p>}
        <div className="row">
          <button type="button" className="primary" disabled={!ready || !selected || upload.isPending} onClick={() => upload.mutate()}>
            {t("samples.upload", { n: ready })}
          </button>
        </div>
        {commit && (
          <p role="status">
            {t("samples.committed", { n: commit.samples, f: commit.fingerprints.length, state: commit.ingestion })}
            {commit.failures.map((f) => (
              <span key={f.key} className="error">
                {" "}
                {f.key}: {f.error}
              </span>
            ))}
          </p>
        )}
      </div>
      <p>
        {t("samples.kb")}: <strong>{kbState}</strong>
      </p>
      <h2>{t("samples.list")}</h2>
      {samples.data?.length === 0 && <p className="muted">{t("samples.none")}</p>}
      <ul className="list">
        {samples.data?.map((s) => (
          <li key={s.key} className="row between">
            <span>
              {s.name} <span className="badge">{t(`kind.${s.kind}` as MessageKey)}</span>
            </span>
            <button type="button" className="danger" onClick={() => remove.mutate(s.key ?? "")}>
              {t("common.delete")}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
