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


import { jsonResponse } from "./auth.js";
import { handleAssistant } from "./assistant/index.js";
import { postIngest } from "./ingest/index.js";
import { getAppliedKeys, getRecentKeys, getSourceHealth, getSourceQuality } from "./recent-keys.js";

const ALLOWED_METHODS = "GET, POST, PUT, PATCH, DELETE, OPTIONS";
const ALLOWED_HEADERS = "Authorization, Content-Type, Idempotency-Key, X-Applier-Key";

function configuredOrigin(): string | null {
  const configured = process.env.FRONTEND_URL?.trim();
  if (!configured) return null;
  try {
    return new URL(configured).origin;
  } catch {
    return null;
  }
}

function applyCors(request: Request, response: Response): Response {
  const requestOrigin = request.headers.get("origin");
  const allowedOrigin = configuredOrigin();
  const headers = new Headers(response.headers);
  if (requestOrigin && allowedOrigin && requestOrigin === allowedOrigin) {
    headers.set("access-control-allow-origin", allowedOrigin);
    headers.set("access-control-allow-methods", ALLOWED_METHODS);
    headers.set("access-control-allow-headers", ALLOWED_HEADERS);
    headers.set("access-control-max-age", "600");
    headers.append("vary", "Origin");
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

async function dispatch(request: Request): Promise<Response> {
  const pathname = new URL(request.url).pathname.replace(/\/+$/, "") || "/";
  if (request.method === "OPTIONS") return new Response(null, { status: 204 });
  if (pathname.endsWith("/recent-keys")) return getRecentKeys(request);
  if (pathname.endsWith("/applied-keys")) return getAppliedKeys(request);
  if (pathname.endsWith("/source-health")) return getSourceHealth(request);
  if (pathname.endsWith("/source-quality") && !pathname.includes("/assistant/")) return getSourceQuality(request);
  if (pathname.endsWith("/ingest")) return postIngest(request);
  if (pathname.includes("/assistant/")) return handleAssistant(request);
  if (request.method === "GET" && pathname === "/") {
    return jsonResponse({
      service: "ooccupy-data-engine",
      version: "2.3.0",
      endpoints: {
        ingestion: ["/recent-keys", "/applied-keys", "/source-health", "/source-quality", "/ingest"],
        assistant: [
          "GET /assistant/overview", "GET /assistant/analytics", "GET /assistant/export", "GET /assistant/jobs", "POST /assistant/compare", "GET /assistant/identity-review", "PUT /assistant/identity-review/:id", "GET /assistant/source-quality",
          "GET|POST /assistant/interviews", "PUT|DELETE /assistant/interviews/:id", "GET|POST /assistant/reminders", "PUT /assistant/reminders/:id", "GET|PUT /assistant/profile",
          "POST /assistant/bootstrap", "GET|PUT /assistant/facts", "POST /assistant/match",
          "POST /assistant/digest", "GET /assistant/digest/latest", "GET /assistant/digests",
          "GET|POST /assistant/materials", "POST /assistant/documents/ingest",
          "POST /assistant/answer", "POST /assistant/autofill", "POST /assistant/jobs/status",
          "GET|POST /assistant/applications", "GET /assistant/saved", "DELETE /assistant/saved/:job_id",
        ],
      },
    });
  }
  return jsonResponse({ error: "Not found" }, 404);
}

/** One Neon Function dispatcher with an exact-origin browser allowlist. */
export default {
  async fetch(request: Request): Promise<Response> {
    return applyCors(request, await dispatch(request));
  },
};
