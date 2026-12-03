// SPDX-License-Identifier: Apache-2.0
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ROUTE_KEYS, type NotificationSettings, type RouteKey } from "../api/types";
import { useI18n } from "../i18n/I18nProvider";
import type { MessageKey } from "../i18n/messages";
import { errorText, useApi } from "../services";

const CHANNEL_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;

export function NotificationsPage() {
  const api = useApi();
  const { t } = useI18n();
  const client = useQueryClient();
  const settings = useQuery({ queryKey: ["notifications"], queryFn: api.getNotifications });
  const patterns = useQuery({ queryKey: ["patterns"], queryFn: api.eventPatterns });
  const [draft, setDraft] = useState<NotificationSettings>({ channels: [], routes: {} });
  const [channel, setChannel] = useState("");

  useEffect(() => {
    if (settings.data) setDraft(settings.data);
  }, [settings.data]);

  const save = useMutation({
    mutationFn: () => api.putNotifications(draft),
    onSuccess: async (data) => {
      client.setQueryData(["notifications"], data);
      await client.invalidateQueries({ queryKey: ["patterns"] });
    },
  });
  const channels = draft.channels ?? [];
  const routes = draft.routes ?? {};
  const toggle = (route: RouteKey, ch: string, on: boolean) => {
    const current = routes[route] ?? [];
    setDraft({ ...draft, routes: { ...routes, [route]: on ? [...current, ch] : current.filter((c) => c !== ch) } });
  };
  const addChannel = () => {
    const value = channel.trim().toLowerCase();
    if (!CHANNEL_RE.test(value) || channels.includes(value)) return;
    setDraft({ ...draft, channels: [...channels, value] });
    setChannel("");
  };
  const removeChannel = (ch: string) =>
    setDraft({
      channels: channels.filter((c) => c !== ch),
      routes: Object.fromEntries(Object.entries(routes).map(([k, v]) => [k, (v ?? []).filter((c) => c !== ch)])),
    });

  return (
    <section>
      <h1>{t("notifications.title")}</h1>
      <p className="muted">{t("notifications.help")}</p>
      <div className="card form">
        <h2>{t("notifications.channels")}</h2>
        <div className="row wrap">
          {channels.map((ch) => (
            <span key={ch} className="badge">
              {ch}{" "}
              <button type="button" aria-label={`${t("common.remove")} ${ch}`} onClick={() => removeChannel(ch)}>
                ×
              </button>
            </span>
          ))}
        </div>
        <div className="row">
          <input
            aria-label={t("notifications.newChannel")}
            placeholder={t("notifications.newChannel")}
            value={channel}
            onChange={(e) => setChannel(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), addChannel())}
          />
          <button type="button" onClick={addChannel} disabled={!CHANNEL_RE.test(channel.trim().toLowerCase())}>
            {t("common.add")}
          </button>
        </div>
        <h2>{t("notifications.routes")}</h2>
        <table>
          <thead>
            <tr>
              <th />
              {channels.map((ch) => (
                <th key={ch}>{ch}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ROUTE_KEYS.map((route) => (
              <tr key={route}>
                <th scope="row">{t(`route.${route}` as MessageKey)}</th>
                {channels.map((ch) => (
                  <td key={ch}>
                    <input
                      type="checkbox"
                      aria-label={`${route} ${ch}`}
                      checked={(routes[route] ?? []).includes(ch)}
                      onChange={(e) => toggle(route, ch, e.target.checked)}
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {save.error && <p role="alert" className="error">{errorText(save.error, t)}</p>}
        {save.isSuccess && <p role="status">{t("common.saved")}</p>}
        <button type="button" className="primary" onClick={() => save.mutate()} disabled={save.isPending}>
          {t("common.save")}
        </button>
      </div>
      {patterns.data && (
        <div className="card">
          <h2>{t("notifications.patterns", { bus: patterns.data.eventBusName })}</h2>
          {Object.entries(patterns.data.patterns).map(([ch, pattern]) => (
            <div key={ch}>
              <strong>{ch}</strong>
              <pre aria-label={`pattern ${ch}`}>{JSON.stringify(pattern, null, 2)}</pre>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
