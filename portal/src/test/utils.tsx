// SPDX-License-Identifier: Apache-2.0
import { QueryClient } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Root } from "../Root";
import type { Authenticator } from "../auth/types";
import { EMPTY_CONFIG } from "../config";

export function renderPortal(authenticator?: Authenticator) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const user = userEvent.setup();
  const view = render(<Root config={EMPTY_CONFIG} authenticator={authenticator} queryClient={queryClient} />);
  return { user, ...view };
}

export async function openPage(user: ReturnType<typeof userEvent.setup>, name: RegExp | string) {
  await user.click(await screen.findByRole("button", { name }));
}

export const pdf = (name: string, content = "%PDF-1.4 synthetic") =>
  new File([`${content} ${name}`], name, { type: "application/pdf" });

/** A file inside a chosen folder (what <input webkitdirectory> returns). */
export function inFolder(path: string): File {
  const file = pdf(path.split("/").pop()!);
  Object.defineProperty(file, "webkitRelativePath", { value: path });
  return file;
}
