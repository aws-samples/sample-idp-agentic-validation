// SPDX-License-Identifier: Apache-2.0
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Root } from "./Root";
import { loadConfig } from "./config";
import "./index.css";
import { applyBranding, cachedBranding } from "./theme";

const cached = cachedBranding();
if (cached) applyBranding(cached); // no flash of the default colors on reload

const root = createRoot(document.getElementById("root")!);

async function start() {
  const config = await loadConfig();
  if (config.useMocks) {
    const { worker } = await import("./mocks/browser");
    await worker.start({
      onUnhandledRequest: "bypass",
      quiet: true,
      serviceWorker: { url: `${import.meta.env.BASE_URL}mockServiceWorker.js` },
    });
  }
  root.render(
    <StrictMode>
      <Root config={config} />
    </StrictMode>,
  );
}

start().catch(() => {
  root.render(<p role="alert">No fue posible cargar la configuración del portal · The portal configuration could not be loaded.</p>);
});
