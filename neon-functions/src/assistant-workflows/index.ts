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


import { handleAnalytics, handleExport } from "./reporting.js";
import { handleAssistantSourceQuality, handleCompare, handleIdentityReview } from "./analysis.js";
import { handleInterviews, handleReminders } from "./scheduling.js";

export async function handleAssistantWorkflows(request: Request, path: string): Promise<Response | null> {
  if (path.endsWith("/assistant/compare") && request.method === "POST") return handleCompare(request);
  if (path.endsWith("/assistant/identity-review") || path.includes("/assistant/identity-review/")) return handleIdentityReview(request, path);
  if (path.endsWith("/assistant/source-quality")) return handleAssistantSourceQuality(request);
  if (path.endsWith("/assistant/analytics") && request.method === "GET") return handleAnalytics();
  if (path.endsWith("/assistant/export") && request.method === "GET") return handleExport(request);
  if (path.endsWith("/assistant/interviews") || path.includes("/assistant/interviews/")) return handleInterviews(request, path);
  if (path.endsWith("/assistant/reminders") || path.includes("/assistant/reminders/")) return handleReminders(request, path);
  return null;
}
