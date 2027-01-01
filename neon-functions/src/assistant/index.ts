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


import { isAuthorizedFor, jsonResponse, unauthorizedResponse } from "../auth.js";
import { handleAssistantWorkflows } from "../assistant-workflows/index.js";
import { handleAutofill } from "./autofill.js";
import { handleDigest, handleDigestHistory, handleLatestDigest } from "./digest.js";
import { handleApplication, handleAssistantOverview, handleJobAction, handleJobs, handleSavedRemoval } from "./jobs.js";
import { handleAnswer, handleDocumentIngest, handleMaterials, listMaterials } from "./materials.js";
import { handleBootstrap, handleFacts, handleMatch, handleProfile } from "./profile.js";
import { AssistantInputError, checkAssistantRateLimit, safeError } from "./shared.js";

export async function handleAssistant(request: Request): Promise<Response> {
  if (!isAuthorizedFor(request, "APPLIER_API_KEY", "x-applier-key")) return unauthorizedResponse();
  const path = new URL(request.url).pathname.replace(/\/+$/, "");
  try {
    const limited = await checkAssistantRateLimit(path, request);
    if (limited) return limited;
    const workflowResponse = await handleAssistantWorkflows(request, path);
    if (workflowResponse) return workflowResponse;
    if (path.endsWith("/assistant/overview") && request.method === "GET") return await handleAssistantOverview();
    if (path.endsWith("/assistant/jobs") && request.method === "GET") return await handleJobs(request);
    if (path.endsWith("/assistant/digests") && request.method === "GET") return await handleDigestHistory(request);
    if (path.includes("/assistant/saved/") && request.method === "DELETE") return await handleSavedRemoval(request);
    if (path.endsWith("/assistant/profile")) return await handleProfile(request);
    if (path.endsWith("/assistant/bootstrap") && request.method === "POST") return await handleBootstrap(request);
    if (path.endsWith("/assistant/facts")) return await handleFacts(request);
    if (path.endsWith("/assistant/match") && request.method === "POST") return await handleMatch(request);
    if (path.endsWith("/assistant/digest") && request.method === "POST") return await handleDigest(request);
    if (path.endsWith("/assistant/digest/latest") && request.method === "GET") return await handleLatestDigest();
    if (path.endsWith("/assistant/materials") && request.method === "GET") return await listMaterials(request);
    if (path.endsWith("/assistant/materials") && request.method === "POST") return await handleMaterials(request);
    if (path.endsWith("/assistant/documents/ingest") && request.method === "POST") return await handleDocumentIngest(request);
    if (path.endsWith("/assistant/answer") && request.method === "POST") return await handleAnswer(request);
    if (path.endsWith("/assistant/autofill") && request.method === "POST") return await handleAutofill(request);
    if (path.endsWith("/assistant/jobs/status") && request.method === "POST") return await handleJobAction(request);
    if (path.endsWith("/assistant/applications") && request.method === "POST") return await handleApplication(request);
    if (path.endsWith("/assistant/applications") && request.method === "GET") {
      const rows = await getSql().query("SELECT id,job_id,title,company,job_url,apply_url,status,tailored_notes,job_description,job_snapshot,source,applied_at,updated_at FROM applied_jobs ORDER BY applied_at DESC LIMIT 200", []);
      return jsonResponse({ applications: rows });
    }
    if (path.endsWith("/assistant/saved") && request.method === "GET") {
      const rows = await getSql().query("SELECT * FROM saved_jobs ORDER BY saved_at DESC LIMIT 500", []);
      return jsonResponse({ saved_jobs: rows });
    }
    return jsonResponse({ error: "Assistant endpoint not found" }, 404);
  } catch (error) {
    if (error instanceof AssistantInputError) return jsonResponse({ error: error.message }, error.status);
    console.error("assistant endpoint failed", { path, error: safeError(error) });
    /* Internal database/provider errors stay in server logs; never echo them to clients. */
    return jsonResponse({ error: "Assistant request failed" }, 500);
  }
}
