// SPDX-License-Identifier: Apache-2.0
// Logo + name. If the logo URL fails, it falls back to an initial in the brand color.
import { useEffect, useState } from "react";

export function BrandMark({ name, logoUrl }: { name: string; logoUrl?: string | null }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [logoUrl]);
  return (
    <div className="brand">
      {logoUrl && !failed ? (
        <img src={logoUrl} alt="" className="logo" onError={() => setFailed(true)} />
      ) : (
        <span className="logo-fallback" aria-hidden="true">
          {(name.trim()[0] ?? "D").toUpperCase()}
        </span>
      )}
      <strong className="brand-name">{name}</strong>
    </div>
  );
}
