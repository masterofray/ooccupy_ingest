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


import { jsonResponse } from "../auth.js";

export type QueryRow = Record<string, unknown>;
export const JOB_COLUMNS = "id,title,company,title_norm,company_norm,location,is_remote,salary_min,salary_max,salary_currency,salary_period,salary_min_annualized,salary_max_annualized,remote_type,tags,visa_sponsorship,employment_type,seniority,url,apply_url,raw_meta,source,published_at,description,content_hash";

export async function readBody(request: Request): Promise<unknown> {
  try {
    return await request.json() as unknown;
  } catch {
    return null;
  }
}

export function errorResponse(message: string, status = 400): Response {
  return jsonResponse({ error: message }, status);
}
