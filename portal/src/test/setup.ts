// SPDX-License-Identifier: Apache-2.0
import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach } from "vitest";
import { startMockSession } from "../auth/mockAuth";
import { polling } from "../features/TestValidationPage";
import { mockTiming, resetDb } from "../mocks/handlers";
import { server } from "../mocks/server";


// jsdom's Blob/File lack arrayBuffer()/text()/stream(); the multipart body of the presigned POST
// (FormData with the file) needs them to be serialized in the MSW interceptor.
const readBlob = (blob: Blob) =>
  new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
Blob.prototype.arrayBuffer ??= function (this: Blob) {
  return readBlob(this);
};
Blob.prototype.text ??= async function (this: Blob) {
  return new TextDecoder().decode(await readBlob(this));
};
Blob.prototype.stream ??= function (this: Blob) {
  const data = readBlob(this);
  return new ReadableStream<Uint8Array>({
    async start(controller) {
      controller.enqueue(new Uint8Array(await data));
      controller.close();
    },
  });
} as Blob["stream"];
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
beforeEach(() => {
  Object.assign(mockTiming, { fastGateMs: 20, screenMs: 20, processingMs: 40 });
  Object.assign(polling, { liveMs: 30, processingMs: 30 });
  resetDb();
  startMockSession(); // tests start signed in (as an admin)
});
afterEach(() => {
  cleanup();
  server.resetHandlers();
  window.sessionStorage.clear();
  window.localStorage.clear();
});
afterAll(() => server.close());
