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
import { getSql } from "../db.js";
import { interviewPatchSchema, interviewSchema, reminderPatchSchema, reminderSchema } from "../assistant-workflow-schema.js";
import { errorResponse, readBody, type QueryRow } from "./shared.js";

export async function handleInterviews(request: Request, path: string): Promise<Response> {
  const sql = getSql();
  if (path.endsWith("/assistant/interviews")) {
    if (request.method === "GET") {
      const params = new URL(request.url).searchParams;
      const upcomingOnly = params.get("upcoming_only") !== "false";
      const rows = await sql.query(
        `SELECT interview_id,job_id,company,role,scheduled_at,timezone,meeting_url,status,notes,created_at,updated_at
         FROM interviews WHERE ($1::boolean=FALSE OR (status='scheduled' AND scheduled_at >= NOW()))
         ORDER BY scheduled_at ASC LIMIT 200`, [upcomingOnly],
      );
      return jsonResponse({ interviews: rows });
    }
    if (request.method !== "POST") return errorResponse("Method not allowed", 405);
    const parsed = interviewCreateSchema.safeParse(await readBody(request));
    if (!parsed.success) return jsonResponse({ error: "Invalid interview", details: parsed.error.flatten() }, 400);
    const value = parsed.data;
    const rows = await sql.query(
      `INSERT INTO interviews (job_id,company,role,scheduled_at,timezone,meeting_url,notes)
       VALUES ($1,$2,$3,$4::timestamptz,$5,$6,$7)
       RETURNING interview_id,job_id,company,role,scheduled_at,timezone,meeting_url,status,notes,created_at`,
      [value.job_id ?? null, value.company, value.role, value.scheduled_at, value.timezone, value.meeting_url ?? null, value.notes],
    );
    return jsonResponse({ interview: rows[0] }, 201);
  }
  const id = path.split("/").pop() || "";
  if (!/^[0-9a-f-]{36}$/i.test(id)) return errorResponse("Invalid interview_id");
  if (request.method === "PUT") {
    const parsed = interviewUpdateSchema.safeParse(await readBody(request));
    if (!parsed.success) return jsonResponse({ error: "Invalid interview update", details: parsed.error.flatten() }, 400);
    const value = parsed.data;
    const rows = await sql.query(
      `UPDATE interviews SET status=COALESCE($2,status),scheduled_at=COALESCE($3::timestamptz,scheduled_at),
         timezone=COALESCE($4,timezone),meeting_url=CASE WHEN $5::boolean THEN $6 ELSE meeting_url END,
         notes=COALESCE($7,notes),updated_at=NOW()
       WHERE interview_id=$1::uuid
       RETURNING interview_id,job_id,company,role,scheduled_at,timezone,meeting_url,status,notes,updated_at`,
      [id, value.status ?? null, value.scheduled_at ?? null, value.timezone ?? null,
        Object.prototype.hasOwnProperty.call(value, "meeting_url"), value.meeting_url ?? null, value.notes ?? null],
    );
    return rows[0] ? jsonResponse({ interview: rows[0] }) : errorResponse("Interview not found", 404);
  }
  if (request.method === "DELETE") {
    const rows = await sql.query("UPDATE interviews SET status='cancelled',updated_at=NOW() WHERE interview_id=$1::uuid RETURNING interview_id,status", [id]);
    return rows[0] ? jsonResponse({ interview: rows[0] }) : errorResponse("Interview not found", 404);
  }
  return errorResponse("Method not allowed", 405);
}

export async function handleReminders(request: Request, path: string): Promise<Response> {
  const sql = getSql();
  if (path.endsWith("/assistant/reminders")) {
    if (request.method === "GET") {
      const includeDone = new URL(request.url).searchParams.get("include_done") === "true";
      const rows = await sql.query(
        `SELECT reminder_id,job_id,title,message,due_at,timezone,status,created_at,updated_at
         FROM reminders WHERE ($1::boolean=TRUE OR status='pending')
         ORDER BY due_at ASC LIMIT 300`, [includeDone],
      );
      return jsonResponse({ reminders: rows });
    }
    if (request.method !== "POST") return errorResponse("Method not allowed", 405);
    const parsed = reminderCreateSchema.safeParse(await readBody(request));
    if (!parsed.success) return jsonResponse({ error: "Invalid reminder", details: parsed.error.flatten() }, 400);
    const value = parsed.data;
    const rows = await sql.query(
      `INSERT INTO reminders (job_id,title,message,due_at,timezone)
       VALUES ($1,$2,$3,$4::timestamptz,$5)
       RETURNING reminder_id,job_id,title,message,due_at,timezone,status,created_at`,
      [value.job_id ?? null, value.title, value.message, value.due_at, value.timezone],
    );
    return jsonResponse({ reminder: rows[0] }, 201);
  }
  const id = path.split("/").pop() || "";
  if (!/^[0-9a-f-]{36}$/i.test(id)) return errorResponse("Invalid reminder_id");
  if (request.method !== "PUT") return errorResponse("Method not allowed", 405);
  const parsed = reminderUpdateSchema.safeParse(await readBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid reminder update", details: parsed.error.flatten() }, 400);
  const rows = await sql.query(
    `UPDATE reminders SET status=$2,updated_at=NOW() WHERE reminder_id=$1::uuid
     RETURNING reminder_id,job_id,title,message,due_at,timezone,status,updated_at`,
    [id, parsed.data.status],
  );
  return rows[0] ? jsonResponse({ reminder: rows[0] }) : errorResponse("Reminder not found", 404);
}
