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

export interface CandidateProfile {
  full_name?: string | null;
  headline?: string | null;
  cv_text?: string | null;
  anchor_skill?: string | null;
  target_titles?: string[];
  primary_skills?: string[];
  secondary_skills?: string[];
  years_experience?: number | null;
  seniority?: string | null;
  location?: string | null;
  country?: string | null;
  salary_expectation?: Record<string, unknown>;
  preferences?: Record<string, unknown>;
  profile_version?: number;
  email?: string | null;
  phone?: string | null;
  linkedin_url?: string | null;
  github_url?: string | null;
  website_url?: string | null;
}

export interface JobForMatch {
  id: string;
  title: string;
  company: string;
  location: string;
  is_remote: boolean;
  description: string;
  salary_min?: number | null;
  salary_max?: number | null;
  salary_currency?: string | null;
  tags?: string[];
  visa_sponsorship?: boolean;
  employment_type?: string | null;
  seniority?: string | null;
  raw_meta?: Record<string, unknown> | null;
}

export interface MatchAssessment {
  score: number;
  breakdown: Record<string, number>;
  strengths: string[];
  gaps: string[];
  blockers: string[];
  matched_skills: string[];
  missing_skills: string[];
  deterministic_score: number;
  ai_score?: number | null;
}
