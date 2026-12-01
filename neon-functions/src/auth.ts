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


import { createHash, timingSafeEqual } from "node:crypto";

/**
 * Compare fixed-size digests so timingSafeEqual does not reveal secret length.
 * Bearer tokens and X-* keys are never logged or included in error messages.
 */
export function isAuthorizedFor(
  request: Request,
  envName: "INGEST_API_KEY" | "APPLIER_API_KEY" = "INGEST_API_KEY",
  headerName = "authorization",
): boolean {
  const expected = process.env[envName];
  const providedHeader = request.headers.get(headerName) || "";
  const candidate = headerName.toLowerCase() === "authorization"
    ? /^Bearer\s+(\S+)$/i.exec(providedHeader)?.[1]
    : providedHeader.trim();
  if (!expected || !candidate) return false;
  const candidateDigest = createHash("sha256").update(candidate, "utf8").digest();
  const expectedDigest = createHash("sha256").update(expected, "utf8").digest();
  return timingSafeEqual(candidateDigest, expectedDigest);
}

export function isAuthorized(request: Request): boolean {
  return isAuthorizedFor(request, "INGEST_API_KEY");
}

export function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer",
    },
  });
}

export function unauthorizedResponse(): Response {
  return jsonResponse({ error: "Unauthorized" }, 401);
}
