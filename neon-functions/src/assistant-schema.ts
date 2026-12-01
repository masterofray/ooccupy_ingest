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

const stringList = z.array(z.string().trim().min(1).max(120)).max(100).default([]);

export const profileSchema = z.object({
  full_name: z.string().trim().max(200).nullable().optional(),
  headline: z.string().trim().max(500).nullable().optional(),
  email: z.string().trim().email().max(320).nullable().optional(),
  phone: z.string().trim().max(80).nullable().optional(),
  location: z.string().trim().max(200).nullable().optional(),
  country: z.string().trim().max(120).nullable().optional(),
  linkedin_url: z.string().url().max(500).nullable().optional(),
  github_url: z.string().url().max(500).nullable().optional(),
  website_url: z.string().url().max(500).nullable().optional(),
  cv_text: z.string().max(100_000).optional(),
  anchor_skill: z.string().trim().max(120).nullable().optional(),
  target_titles: stringList.optional(),
  primary_skills: stringList.optional(),
  secondary_skills: stringList.optional(),
  search_terms: stringList.optional(),
  keywords: stringList.optional(),
  years_experience: z.number().int().min(0).max(70).nullable().optional(),
  seniority: z.enum(["intern", "junior", "mid", "senior", "lead", "staff", "principal", "manager", "director"]).nullable().optional(),
  salary_expectation: z.record(z.string(), z.unknown()).optional(),
  preferences: z.record(z.string(), z.unknown()).optional(),
}).strict();

export const bootstrapSchema = z.object({ resume_text: z.string().trim().min(100).max(100_000), filename: z.string().max(255).optional() }).strict();
export const factSchema = z.object({ key: z.string().trim().min(1).max(120), value: z.string().trim().max(4_000), category: z.string().max(80).optional(), sensitive: z.boolean().default(false) }).strict();
export const factsSchema = z.object({ facts: z.array(factSchema).min(1).max(100) }).strict().superRefine((payload, context) => {
  const seen = new Set<string>();
  payload.facts.forEach((fact, index) => {
    const key = fact.key.trim().toLowerCase();
    if (seen.has(key)) context.addIssue({ code: "custom", path: ["facts", index, "key"], message: "Fact keys must be unique within a request" });
    seen.add(key);
  });
});
export const matchSchema = z.object({ job_id: z.string().regex(/^[a-f0-9]{32}$/), use_ai: z.boolean().default(true) }).strict();
export const digestSchema = z.object({
  max_jobs: z.number().int().min(1).max(100).default(50),
  min_score: z.number().int().min(0).max(100).default(0),
  include_ai: z.boolean().default(true),
  refresh_existing: z.boolean().default(false),
  trigger_source: z.enum(["schedule", "manual", "local"]).default("manual"),
  run_id: z.string().uuid().optional(),
}).strict();
export const jobActionSchema = z.object({
  job_id: z.string().regex(/^[a-f0-9]{32}$/),
  status: z.enum(["new", "saved", "skipped"]),
  notes: z.string().max(4_000).optional(),
}).strict();
export const applicationSchema = z.object({ job_id: z.string().regex(/^[a-f0-9]{32}$/), status: z.enum(["applied", "interview", "offer", "rejected", "withdrawn"]), notes: z.string().max(4_000).optional(), tailored_notes: z.record(z.string(), z.unknown()).default({}) }).strict();
export const materialsSchema = z.object({
  job_id: z.string().regex(/^[a-f0-9]{32}$/),
  kinds: z.array(z.enum(["cover_letter", "resume_bullets", "interview_brief"]))
    .min(1).max(3).refine((values) => new Set(values).size === values.length, "Document kinds must be unique"),
}).strict();
export const documentIngestSchema = z.object({
  job_url: z.string().url().max(4_096),
  job_title: z.string().trim().min(1).max(500),
  company: z.string().trim().min(1).max(300),
  kind: z.enum(["cover_letter", "resume", "resume_bullets", "interview_brief"]),
  format: z.enum(["markdown", "html", "text", "pdf_url"]).default("markdown"),
  content: z.string().trim().min(1).max(100_000),
  job_description: z.string().max(40_000).optional(),
  source: z.enum(["internal", "uploaded", "external"]).default("uploaded"),
}).strict();
export const answerSchema = z.object({ job_id: z.string().regex(/^[a-f0-9]{32}$/).optional(), question: z.string().trim().min(3).max(2_000), kind: z.enum(["free", "application"]).default("application") }).strict();

export interface FormFieldInput {
  id: string;
  kind: string;
  label?: string;
  name?: string;
  placeholder?: string;
  required?: boolean;
  current_value?: string;
  max_length?: number;
  options?: Array<{ value: string; text: string }>;
  autocomplete?: string;
  input_type?: string;
}
export const autofillSchema = z.object({
  job_id: z.string().regex(/^[a-f0-9]{32}$/).optional(),
  page_url: z.string().url().max(4_096),
  page_title: z.string().max(500).optional(),
  page_text: z.string().max(10_000).optional(),
  fields: z.array(z.object({
    id: z.string().min(1).max(200), kind: z.string().max(40), label: z.string().max(500).optional(),
    name: z.string().max(300).optional(), placeholder: z.string().max(500).optional(), autocomplete: z.string().max(100).optional(),
    input_type: z.string().max(40).optional(),
    required: z.boolean().optional(), current_value: z.string().max(20_000).optional(),
    max_length: z.number().int().positive().max(20_000).optional(),
    options: z.array(z.object({ value: z.string().max(500), text: z.string().max(500) })).max(100).optional(),
  }).strict()).max(200),
}).strict();
