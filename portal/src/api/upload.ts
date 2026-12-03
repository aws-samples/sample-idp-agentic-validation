// SPDX-License-Identifier: Apache-2.0
// Direct upload to S3 with what the API returns: a presigned POST form (documents) or a
// presigned PUT (admin samples).
// - XMLHttpRequest because fetch does not expose the upload progress.
// - EXACTLY the upload.headers are sent (Content-Type and the KMS ones): they are part of the
//   signature; if one is missing or different S3 answers 403.
// - POST: every `fields` entry first, then the file as the LAST part named `file`; no headers set
//   (the browser adds the multipart boundary). S3 enforces `maxBytes` (400 EntityTooLarge).
// - The API token is never sent to S3.
import type { PostUpload, Upload } from "./types";

export type UploadErrorCode = "expired" | "failed" | "network" | "tooLarge";

export class UploadError extends Error {
  readonly code: UploadErrorCode;
  readonly status: number;

  constructor(code: UploadErrorCode, status = 0) {
    super(code);
    this.name = "UploadError";
    this.code = code;
    this.status = status;
  }
}

export const MAX_SAMPLE_BYTES = 20 * 1024 * 1024;

export const MAX_LOGO_BYTES = 512 * 1024;
export const LOGO_TYPES = ["image/png", "image/jpeg", "image/webp"] as const;
export type LogoType = (typeof LOGO_TYPES)[number];
export const isLogoType = (type: string): type is LogoType => (LOGO_TYPES as readonly string[]).includes(type);

export function isPdfFile(file: File): boolean {
  return file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
}

export function uploadFile(upload: Upload | PostUpload, file: File, onProgress?: (fraction: number) => void): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    // Same limit S3 enforces: fail before sending the bytes
    if (file.size > upload.maxBytes) {
      reject(new UploadError("tooLarge"));
      return;
    }
    const xhr = new XMLHttpRequest();
    let body: FormData | File = file;
    xhr.open(upload.method, upload.url);
    if (upload.method === "POST") {
      const form = new FormData();
      for (const [name, value] of Object.entries(upload.fields)) form.append(name, value);
      form.append("file", file);
      body = form;
    } else {
      for (const [name, value] of Object.entries(upload.headers)) xhr.setRequestHeader(name, value);
    }
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(1);
        resolve();
      } else {
        const tooLarge = xhr.status === 400 && xhr.responseText.includes("EntityTooLarge");
        reject(new UploadError(tooLarge ? "tooLarge" : xhr.status === 403 ? "expired" : "failed", xhr.status));
      }
    };
    xhr.onerror = () => reject(new UploadError("network"));
    xhr.send(body);
  });
}
