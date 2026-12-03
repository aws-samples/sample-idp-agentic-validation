// SPDX-License-Identifier: Apache-2.0
// Branding → CSS variables. The whole UI reads --primary and its derived colors, so one setting
// recolors buttons, navigation, focus rings and badges. The last branding is cached in
// localStorage so the login screen and the first paint already show the client's brand.
import type { BrandingSettings } from "./api/types";

export const DEFAULT_BRANDING: Required<Pick<BrandingSettings, "name" | "primaryColor" | "defaultLanguage">> & {
  logoUrl: string | null;
} = { name: "Document Validator", primaryColor: "#2563eb", defaultLanguage: "es", logoUrl: null };

const CACHE_KEY = "docval:branding";
export const HEX_RE = /^#[0-9a-fA-F]{6}$/;

function channel(hex: string, i: number): number {
  const v = parseInt(hex.slice(1 + i * 2, 3 + i * 2), 16) / 255;
  return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
}

/** WCAG relative luminance of a #rrggbb color. */
export function luminance(hex: string): number {
  return 0.2126 * channel(hex, 0) + 0.7152 * channel(hex, 1) + 0.0722 * channel(hex, 2);
}

export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** Text color that reads best on the primary color (white or near-black). */
export function textOn(hex: string): "#ffffff" | "#111827" {
  return contrastRatio(hex, "#ffffff") >= contrastRatio(hex, "#111827") ? "#ffffff" : "#111827";
}

/** CSS variables of a primary color (also used, scoped, by the live preview). */
export function themeVars(primary: string): Record<string, string> {
  const color = HEX_RE.test(primary) ? primary : DEFAULT_BRANDING.primaryColor;
  return {
    "--primary": color,
    "--primary-contrast": textOn(color),
    "--primary-hover": `color-mix(in srgb, ${color} 85%, #000)`,
    "--primary-soft": `color-mix(in srgb, ${color} 12%, #fff)`,
  };
}

export function applyBranding(b: BrandingSettings): void {
  const root = document.documentElement;
  for (const [name, value] of Object.entries(themeVars(b.primaryColor ?? DEFAULT_BRANDING.primaryColor))) {
    root.style.setProperty(name, value);
  }
  document.title = `${b.name || DEFAULT_BRANDING.name} · Admin`;
  setFavicon(b.logoUrl ?? null);
  try {
    window.localStorage.setItem(CACHE_KEY, JSON.stringify(b));
  } catch {
    // storage full or disabled: the brand is applied anyway
  }
}

export function cachedBranding(): BrandingSettings | null {
  try {
    const raw = window.localStorage.getItem(CACHE_KEY);
    return raw ? (JSON.parse(raw) as BrandingSettings) : null;
  } catch {
    return null;
  }
}

function setFavicon(url: string | null): void {
  let link = document.querySelector<HTMLLinkElement>("link[rel='icon']");
  if (!url) {
    link?.remove();
    return;
  }
  if (!link) {
    link = document.createElement("link");
    link.rel = "icon";
    document.head.appendChild(link);
  }
  link.href = url;
}
