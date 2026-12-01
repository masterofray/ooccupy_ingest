/*
__________________________________________
author     = "Aryanto"
copyright  = "Copyright 2026, Masterofray/OOccupy"
credits    = ["aryanto"]
version    = "1.2.1"
email      = "aryanto.dandan@gmail.com"
status     = "Development"
created    = "2026-11-24"
__________________________________________
*/


import { createHash } from "node:crypto";

const TRACKING_KEYS = new Set(["ref", "source", "gh_jid", "fbclid"]);

/** Match the Python canonicalizer: lowercase scheme/host, preserve path case, drop tracking keys. */
export function canonicalizeJobUrl(value: string): string {
  const url = new URL(value);
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new TypeError("Job URLs must use HTTP or HTTPS");
  }
  if (url.username || url.password) throw new TypeError("Job URLs must not contain embedded credentials");
  url.protocol = url.protocol.toLowerCase();
  url.hostname = url.hostname.toLowerCase();
  url.hash = "";
  for (const key of [...url.searchParams.keys()]) {
    const normalized = key.toLowerCase();
    if (normalized.startsWith("utm_") || TRACKING_KEYS.has(normalized)) url.searchParams.delete(key);
  }
  const path = url.pathname.replace(/\/+$/, "");
  const query = url.searchParams.toString();
  return `${url.protocol}//${url.host.toLowerCase()}${path}${query ? `?${query}` : ""}`;
}

export function jobIdFromUrl(value: string): string {
  return createHash("sha256").update(canonicalizeJobUrl(value), "utf8").digest("hex").slice(0, 32);
}

export function normalizeRoleKey(value: string): string {
  return value.toLowerCase().normalize("NFKD").replace(/[^a-z0-9+#.]+/g, " ").trim().replace(/\s+/g, " ");
}

export function normalizeCompanyKey(value: string): string {
  const legalSuffix = /(?:\s*,?\s+)(?:incorporated|inc|limited|ltd|llc|l\.l\.c|corp|corporation|plc|gmbh|sarl|pte|pty|llp|lp)\.?\s*$/i;
  let normalized = value.toLowerCase().trim();
  while (legalSuffix.test(normalized)) normalized = normalized.replace(legalSuffix, "").trim();
  return normalized.normalize("NFKD").replace(/[^a-z0-9+#]+/g, " ").trim().replace(/\s+/g, " ");
}
