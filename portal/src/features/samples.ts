// SPDX-License-Identifier: Apache-2.0
// Pure helpers of the folder upload (tested on their own).
import type { SampleKind } from "../api/types";
import { MAX_SAMPLE_BYTES, isPdfFile } from "../api/upload";

const TEMPLATE_DIRS = new Set(["templates", "template", "plantillas", "plantilla", "empty", "vacios", "vacíos"]);
const EXAMPLE_DIRS = new Set(["examples", "example", "ejemplos", "ejemplo", "filled", "llenos"]);

/** Path inside the chosen folder (webkitRelativePath) or the plain name. */
export const relativePath = (file: File): string =>
  (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;

/** Kind from the subfolder names (templates/ or examples/); otherwise the default. */
export function kindOf(path: string, fallback: SampleKind): SampleKind {
  const dirs = path.toLowerCase().split("/").slice(0, -1);
  if (dirs.some((d) => TEMPLATE_DIRS.has(d))) return "TEMPLATE";
  if (dirs.some((d) => EXAMPLE_DIRS.has(d))) return "EXAMPLE";
  return fallback;
}

export type FileProblem = "samples.notPdf" | "samples.tooBig";

export function problemOf(file: File): FileProblem | null {
  if (!isPdfFile(file)) return "samples.notPdf";
  if (file.size > MAX_SAMPLE_BYTES) return "samples.tooBig";
  return null;
}
