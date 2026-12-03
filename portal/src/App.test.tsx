// SPDX-License-Identifier: Apache-2.0
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { createMockAuthenticator } from "./auth/mockAuth";
import { createCognitoAuthenticator, createUserStore } from "./auth/cognito";
import { kindOf, problemOf } from "./features/samples";
import { pollInterval } from "./features/TestValidationPage";
import { db } from "./mocks/handlers";
import { inFolder, openPage, pdf, renderPortal } from "./test/utils";
import type { RequestState } from "./api/types";
import { contrastRatio, textOn, themeVars } from "./theme";

describe("shell", () => {
  it("shows the login and signs in", async () => {
    window.sessionStorage.clear();
    const { user } = renderPortal();
    await user.click(await screen.findByRole("button", { name: "Iniciar sesión" }));
    expect(await screen.findByRole("navigation", { name: "main" })).toBeInTheDocument();
  });

  it("is fail-closed without Cognito configuration", async () => {
    renderPortal(createCognitoAuthenticator({ userPoolId: "", clientId: "", domain: "" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no está configurado");
  });

  it("blocks users outside the admins group", async () => {
    renderPortal(createMockAuthenticator(["readers"]));
    expect(await screen.findByRole("alert")).toHaveTextContent("administradores");
    expect(screen.queryByRole("navigation", { name: "main" })).not.toBeInTheDocument();
  });

  it("applies the branding and switches language", async () => {
    db.branding = { name: "Banco Demo", primaryColor: "#112233", defaultLanguage: "en" };
    const { user } = renderPortal();
    expect(await screen.findByText("Banco Demo")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Document types" })).toBeInTheDocument();
    expect(document.documentElement.style.getPropertyValue("--primary")).toBe("#112233");
    await user.selectOptions(screen.getByLabelText("Language"), "es");
    expect(await screen.findByRole("button", { name: "Tipos de documento" })).toBeInTheDocument();
  });
});

describe("document types", () => {
  it("creates a type with extraction fields", async () => {
    const { user } = renderPortal();
    await user.click(await screen.findByRole("button", { name: "Nuevo" }));
    await user.type(screen.getByLabelText(/Identificador/), "supplier_form");
    await user.type(screen.getByLabelText("Etiqueta en español"), "Registro de proveedor");
    await user.type(screen.getByLabelText("Etiqueta en inglés"), "Supplier form");
    await user.type(screen.getByLabelText("Descripción en español"), "Formulario de registro");
    await user.type(screen.getByLabelText("Descripción en inglés"), "Registration form");
    await user.type(screen.getByLabelText(/Indicadores/), "razón social{enter}NIT");
    await user.click(screen.getByLabelText("AUDIT_REPORT"));
    await user.click(screen.getByRole("button", { name: "Agregar" }));
    await user.type(screen.getByLabelText("Nombre (camelCase)"), "taxId");
    await user.type(screen.getByLabelText("Descripción"), "Identificación tributaria");
    await user.click(screen.getByRole("button", { name: "Guardar" }));
    expect(await screen.findByText("Registro de proveedor")).toBeInTheDocument();
    const saved = db.types.find((t) => t.id === "SUPPLIER_FORM")!;
    expect(saved.indicators).toEqual(["razón social", "NIT"]);
    expect(saved.acceptedAlternatives).toEqual(["AUDIT_REPORT"]);
    expect(saved.extractionFields).toEqual([{ name: "taxId", description: "Identificación tributaria", type: "string" }]);
  });

  it("shows the API error when a type cannot be deleted", async () => {
    db.types[1].acceptedAlternatives = ["AUDIT_REPORT"];
    window.confirm = () => true;
    const { user } = renderPortal();
    const item = (await screen.findByText("Informe de auditoría")).closest("li")!;
    await user.click(within(item).getByRole("button", { name: "Eliminar" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("otros datos");
  });
});

describe("samples", () => {
  it("detects the kind from the subfolder and rejects non-PDFs", () => {
    expect(kindOf("muestras/plantillas/vacio.pdf", "EXAMPLE")).toBe("TEMPLATE");
    expect(kindOf("muestras/examples/a.pdf", "TEMPLATE")).toBe("EXAMPLE");
    expect(kindOf("a.pdf", "TEMPLATE")).toBe("TEMPLATE");
    expect(problemOf(new File(["x"], "foto.png", { type: "image/png" }))).toBe("samples.notPdf");
  });

  it("uploads a folder, commits it and lists the samples", async () => {
    const { user } = renderPortal();
    await openPage(user, "Muestras");
    const folder = screen.getByLabelText("Elegir carpeta");
    await user.upload(folder, [inFolder("auditoria/plantillas/vacio.pdf"), inFolder("auditoria/ejemplos/lleno.pdf")]);
    expect(screen.getByLabelText("auditoria/plantillas/vacio.pdf")).toHaveValue("TEMPLATE");
    await user.click(screen.getByRole("button", { name: "Subir 2 archivo(s)" }));
    expect(await screen.findByRole("status")).toHaveTextContent("2 muestra(s) procesadas, 1 plantilla(s)");
    expect(await screen.findByText("vacio.pdf")).toBeInTheDocument();
    expect(screen.getByText("lleno.pdf")).toBeInTheDocument();
  });
});

describe("service authentication", () => {
  it("saves Auth0 with a write-only secret and tests the connection", async () => {
    const { user } = renderPortal();
    await openPage(user, "Autenticación de la API");
    expect(await screen.findByText(/responde 401/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Dominio del tenant"), "tenant.us.auth0.com");
    await user.type(screen.getByLabelText(/Audience/), "https://api.example.com");
    await user.type(screen.getByLabelText("Scope requerido"), "validate:documents");
    await user.type(screen.getByLabelText("Client ID"), "abc");
    await user.type(screen.getByLabelText("Client secret"), "dummy-value");
    await user.click(screen.getByRole("button", { name: "Guardar" }));
    expect(await screen.findByText("Hay un secreto guardado para el cliente abc.")).toBeInTheDocument();
    expect(screen.getByLabelText("Client secret")).toHaveValue(""); // never shown back
    expect(JSON.stringify(db.auth)).not.toContain("dummy-value");
    await user.click(screen.getByRole("button", { name: "Probar conexión" }));
    expect(await screen.findByText(/Conexión correcta/)).toBeInTheDocument();
  });

  it("shows the deployer allowlist and warns when Auth0 has no allowed clients", async () => {
    db.auth = { ...db.auth, allowedIssuers: ["https://tenant.example.auth0.com/"] };
    const { user } = renderPortal();
    await openPage(user, "Autenticación de la API");
    expect(await screen.findByText("https://tenant.example.auth0.com/")).toBeInTheDocument();
    expect(screen.getByText(/Sin aplicaciones permitidas/)).toBeInTheDocument();
    await user.type(screen.getByLabelText(/Aplicaciones permitidas/), "abc123");
    expect(screen.queryByText(/Sin aplicaciones permitidas/)).not.toBeInTheDocument();
  });
  it("switches to an existing Cognito pool", async () => {
    const { user } = renderPortal();
    await openPage(user, "Autenticación de la API");
    await user.selectOptions(await screen.findByLabelText("Proveedor"), "cognito");
    await user.type(screen.getByLabelText("ID del user pool"), "us-east-1_AbC123");
    await user.type(screen.getByLabelText(/App clients/), "client1");
    await user.type(screen.getByLabelText("Scope requerido"), "docval/validate");
    await user.click(screen.getByRole("button", { name: "Guardar" }));
    await waitFor(() => expect(db.auth.config).toMatchObject({ provider: "cognito", allowedClientIds: ["client1"] }));
  });
});

describe("notifications", () => {
  it("adds channels, routes the rejected outcome and shows the pattern", async () => {
    const { user } = renderPortal();
    await openPage(user, "Notificaciones");
    const input = await screen.findByLabelText(/Nuevo canal/);
    await user.type(input, "whatsapp{enter}");
    await user.type(input, "ses{enter}");
    await user.click(screen.getByLabelText("rejected whatsapp"));
    await user.click(screen.getByRole("button", { name: "Guardar" }));
    await waitFor(() => expect(db.notifications.routes).toEqual({ rejected: ["whatsapp"] }));
    expect(await screen.findByLabelText("pattern whatsapp")).toHaveTextContent('"channels"');
  });
});

describe("test validation", () => {
  it("polls only while something can still change", () => {
    const base = { requestId: "R", createdAt: "", updatedAt: "", summary: { total: 0 }, documents: [] };
    expect(pollInterval({ ...base, status: "COMPLETED" } as unknown as RequestState)).toBe(false);
    expect(pollInterval({ ...base, status: "PROCESSING" } as unknown as RequestState)).toBeGreaterThan(0);
    expect(pollInterval({ ...base, status: "CREATED" } as unknown as RequestState)).toBe(false);
  });

  it("uploads several documents in one request, resubmits and shows the results", async () => {
    const { user } = renderPortal();
    await openPage(user, "Probar validación");
    await user.upload(screen.getByLabelText("Elegir PDF"), [pdf("informe.pdf"), pdf("hoja-blanca.pdf"), pdf("meme.pdf")]);
    await user.click(screen.getByRole("button", { name: "Crear solicitud y subir" }));
    // live rejections: blank (FastGate) and meme (screening)
    expect(await screen.findByText("El documento está en blanco.")).toBeInTheDocument();
    expect(await screen.findByText(/no corresponde a un documento/)).toBeInTheDocument();
    const blank = screen.getByText("hoja-blanca.pdf").closest("li")!;
    await user.upload(within(blank).getByLabelText("Resubir"), pdf("nuevo-informe.pdf", "%PDF ok"));
    await waitFor(() => expect(within(blank).queryByText("El documento está en blanco.")).not.toBeInTheDocument());
    const meme = screen.getByText("meme.pdf").closest("li")!;
    await user.upload(within(meme).getByLabelText("Resubir"), pdf("informe-2.pdf", "%PDF ok"));
    await waitFor(() => expect(within(meme).queryByText(/no corresponde a un documento/)).not.toBeInTheDocument());
    const submit = await screen.findByRole("button", { name: "Enviar a validación" });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(submit);
    expect(await screen.findByText(/COMPLETED/)).toBeInTheDocument();
    expect(await screen.findByText(/3 aprobados/)).toBeInTheDocument();
    const first = screen.getByText("informe.pdf").closest("li")!;
    await user.click(within(first).getByRole("button", { name: "Ver JSON" }));
    expect(within(first).getByLabelText("json DOC-01")).toHaveTextContent("Ana Ruiz Torres");
  });
});

describe("daily quota", () => {
  it("shows the API message when the client quota is exceeded", async () => {
    const { user } = renderPortal();
    await openPage(user, "Probar validación");
    await user.upload(screen.getByLabelText("Elegir PDF"), pdf("QUOTA-FULL.pdf"));
    await user.click(screen.getByRole("button", { name: "Crear solicitud y subir" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Se alcanzó el límite diario de documentos.");
  });
});
describe("upload limit", () => {
  it("rejects a file larger than maxBytes before sending it to S3", async () => {
    const { user } = renderPortal();
    await openPage(user, "Probar validación");
    const big = pdf("enorme.pdf");
    Object.defineProperty(big, "size", { value: 101 * 1024 * 1024 });
    await user.upload(screen.getByLabelText("Elegir PDF"), big);
    await user.click(screen.getByRole("button", { name: "Crear solicitud y subir" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("El archivo supera el tamaño máximo permitido.");
    expect([...db.uploads.keys()].some((k) => k.startsWith("requests/"))).toBe(false);
  });
});
describe("branding", () => {
  it("picks readable text and derived colors from the primary color", () => {
    expect(textOn("#16a34a")).toBe("#111827");
    expect(textOn("#0f172a")).toBe("#ffffff");
    expect(contrastRatio("#ffffff", "#000000")).toBeCloseTo(21, 0);
    expect(themeVars("not-a-color")["--primary"]).toBe("#2563eb");
  });

  it("previews the draft before saving and applies it to the portal after saving", async () => {
    const { user } = renderPortal();
    await openPage(user, "Marca");
    const nameInput = await screen.findByLabelText("Nombre visible");
    await user.clear(nameInput);
    await user.type(nameInput, "Guaiaba");
    const hex = screen.getByLabelText("Color en hexadecimal");
    await user.clear(hex);
    await user.type(hex, "#16a34a");
    const preview = screen.getByRole("complementary", { name: "Vista previa" });
    expect(within(preview).getByText("Guaiaba")).toBeInTheDocument();
    expect(preview.style.getPropertyValue("--primary")).toBe("#16a34a");
    expect(document.documentElement.style.getPropertyValue("--primary")).not.toBe("#16a34a"); // not saved yet
    await user.click(screen.getByRole("button", { name: "Guardar" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Guardado.");
    await waitFor(() => expect(document.documentElement.style.getPropertyValue("--primary")).toBe("#16a34a"));
    expect(db.branding.name).toBe("Guaiaba");
    expect(document.title).toBe("Guaiaba · Admin");
  });

  it("blocks an invalid hex color", async () => {
    const { user } = renderPortal();
    await openPage(user, "Marca");
    const hex = await screen.findByLabelText("Color en hexadecimal");
    await user.clear(hex);
    await user.type(hex, "#12");
    expect(screen.getByText(/#RRGGBB/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Guardar" })).toBeDisabled();
  });

  const image = (name: string, type: string, size = 100) => {
    const file = new File([new Uint8Array(8)], name, { type });
    Object.defineProperty(file, "size", { value: size });
    return file;
  };

  it("uploads a logo with the button, shows it and removes it", async () => {
    const { user } = renderPortal();
    await openPage(user, "Marca");
    await user.upload(await screen.findByLabelText("Subir logo", { selector: "input" }), image("logo.png", "image/png"));
    await waitFor(() => expect(db.branding.logoUrl).toBe("/branding/logo-0123456789abcdef.png"));
    const preview = screen.getByRole("complementary", { name: "Vista previa" });
    await waitFor(() => expect(preview.querySelector("img")).toHaveAttribute("src", "/branding/logo-0123456789abcdef.png"));
    // saving name/color keeps the logo (the form never sends it)
    await user.click(screen.getByRole("button", { name: "Guardar" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Guardado.");
    expect(db.branding.logoUrl).toBe("/branding/logo-0123456789abcdef.png");
    await user.click(screen.getByRole("button", { name: "Quitar logo" }));
    await waitFor(() => expect(db.branding.logoUrl).toBeNull());
    expect(preview.querySelector("img")).toBeNull();
    expect(screen.queryByRole("button", { name: "Quitar logo" })).toBeNull();
  });

  it.each([
    ["an SVG", image("logo.svg", "image/svg+xml"), "El logo debe ser PNG, JPEG o WEBP."],
    ["an oversize image", image("big.png", "image/png", 512 * 1024 + 1), "El logo supera 512 KB."],
  ])("rejects %s without calling the API", async (_label, file, message) => {
    const { user } = renderPortal();
    await openPage(user, "Marca");
    const input = await screen.findByLabelText("Subir logo", { selector: "input" });
    // the accept filter is only a hint: fire the change event as a drag-and-drop would
    fireEvent.change(input, { target: { files: [file] } });
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(db.uploads.has("branding/pending/logo")).toBe(false);
    expect(db.branding.logoUrl).toBeUndefined();
  });

  it("shows the cached brand on the login screen and falls back to an initial without a logo", async () => {
    window.localStorage.setItem("docval:branding", JSON.stringify({ name: "Guaiaba", primaryColor: "#16a34a" }));
    window.sessionStorage.clear();
    renderPortal();
    expect(await screen.findByText("Guaiaba")).toBeInTheDocument();
    expect(screen.getByText("G")).toBeInTheDocument();
  });
});

describe("admin tokens", () => {
  it("keeps the user store in memory, never in a Web Storage", async () => {
    const store = createUserStore();
    await store.set("user:pool:client", JSON.stringify({ id_token: "secret-token" }));
    expect(await store.get("user:pool:client")).toContain("secret-token");
    for (const storage of [window.sessionStorage, window.localStorage]) {
      expect(JSON.stringify({ ...storage })).not.toContain("secret-token");
      expect(Object.keys(storage).some((k) => k.startsWith("oidc.user"))).toBe(false);
    }
  });

  it("does not leave an id_token in sessionStorage after signing in", async () => {
    const { user } = renderPortal();
    await openPage(user, "Marca");
    expect(Object.values({ ...window.sessionStorage }).some((v) => v.includes("id_token"))).toBe(false);
  });
});
