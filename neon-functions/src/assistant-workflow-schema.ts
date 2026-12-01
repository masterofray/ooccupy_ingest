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


import { z } from "zod";

const jobIdSchema = z.string().regex(/^[a-f0-9]{32}$/);
const safeHttpUrl = z.string().url().max(2_048).refine((value) => ["http:", "https:"].includes(new URL(value).protocol));

export const interviewCreateSchema = z.object({
  job_id: jobIdSchema.optional().nullable(),
  company: z.string().trim().min(1).max(300),
  role: z.string().trim().min(1).max(300),
  scheduled_at: z.iso.datetime({ offset: true }),
  timezone: z.string().trim().min(1).max(80).optional().default("UTC"),
  meeting_url: safeHttpUrl.optional().nullable(),
  notes: z.string().max(8_000).optional().default(""),
}).strict();

export const interviewUpdateSchema = z.object({
  status: z.enum(["scheduled", "completed", "cancelled"]).optional(),
  scheduled_at: z.iso.datetime({ offset: true }).optional(),
  timezone: z.string().trim().min(1).max(80).optional(),
  meeting_url: safeHttpUrl.nullable().optional(),
  notes: z.string().max(8_000).optional(),
}).strict().refine((value) => Object.keys(value).length > 0, "at least one field is required");

export const reminderCreateSchema = z.object({
  job_id: jobIdSchema.optional().nullable(),
  title: z.string().trim().min(1).max(240),
  message: z.string().trim().max(4_000).optional().default(""),
  due_at: z.iso.datetime({ offset: true }),
  timezone: z.string().trim().min(1).max(80).optional().default("UTC"),
}).strict();

export const reminderUpdateSchema = z.object({
  status: z.enum(["pending", "done", "dismissed"]),
}).strict();

export const compareJobsSchema = z.object({
  job_ids: z.array(jobIdSchema).min(2).max(5).refine((items) => new Set(items).size === items.length, "job_ids must be unique"),
}).strict();


export const identityReviewSchema = z.object({
  status: z.enum(["review", "confirmed", "dismissed"]),
  reviewer_note: z.string().trim().max(2_000).optional().default(""),
}).strict();
