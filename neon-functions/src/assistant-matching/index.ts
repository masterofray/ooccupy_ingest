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

import { normalizeSalaryPeriod } from "./helpers.js";
import { scoreLocation, scoreSeniority, scoreSkills, scoreTimezone, scoreTitle } from "./scorers.js";
import type { CandidateProfile, JobForMatch, MatchAssessment } from "./types.js";

export type { CandidateProfile, JobForMatch, MatchAssessment } from "./types.js";

export function assessJob(profile: CandidateProfile, job: JobForMatch): MatchAssessment {
  const skills = scoreSkills(profile, job);
  const title = scoreTitle(profile, job);
  const seniority = scoreSeniority(profile, job);
  const location = scoreLocation(profile, job);
  const timezone = scoreTimezone(profile, job);
  const remoteType = String(job.raw_meta?.remote_type || (job.is_remote ? "fully_remote" : "onsite")).toLowerCase();
  const remote = ["fully_remote", "remote", "remote_first"].includes(remoteType) ? 100 : remoteType === "hybrid" ? 60 : 70;
  const preferences = profile.preferences || {};
  const salaryExpectation = profile.salary_expectation || {};
  const minimum = Number(salaryExpectation.minimum || 0);
  const expectedCurrency = String(salaryExpectation.currency || "").toUpperCase();
  const jobCurrency = String(job.salary_currency || "").toUpperCase();
  const currencyMismatch = Boolean(minimum > 0 && expectedCurrency && jobCurrency && expectedCurrency !== jobCurrency);
  const expectedPeriod = normalizeSalaryPeriod(salaryExpectation.period);
  const jobPeriod = normalizeSalaryPeriod(job.raw_meta?.salary_period);
  const salaryPeriodMismatch = Boolean(expectedPeriod && jobPeriod && expectedPeriod !== jobPeriod);
  const salaryPeriodUnknown = Boolean(expectedPeriod && !jobPeriod);
  const salary = currencyMismatch || salaryPeriodMismatch || salaryPeriodUnknown ? 65
    : minimum > 0 && job.salary_min !== null && job.salary_min !== undefined
      ? (job.salary_min >= minimum ? 100 : 35)
      : 65;
  const normalizeType = (value: string): string => value.toLowerCase().replace(/[- ]+/g, "_");
  const allowedTypes = Array.isArray(preferences.allowed_employment_types)
    ? preferences.allowed_employment_types.map((item) => normalizeType(String(item))) : [];
  const employmentBlocker = allowedTypes.length && job.employment_type
    && !allowedTypes.includes(normalizeType(String(job.employment_type)))
    ? "Employment type is outside the candidate's stated preferences" : undefined;
  const breakdown = { skills: skills.score, title, seniority, location: location.score, timezone: timezone.score, remote, salary };
  const score = Math.max(0, Math.min(100, Math.round(
    skills.score * 0.32 + title * 0.19 + seniority * 0.14 + location.score * 0.14 + timezone.score * 0.06 + remote * 0.08 + salary * 0.07,
  )));
  const strengths: string[] = [];
  const gaps: string[] = [];
  const blockers: string[] = [];
  if (skills.matched.length) strengths.push(`Skills overlap: ${skills.matched.slice(0, 8).join(", ")}`);
  if (title >= 80) strengths.push("Job title aligns with one of the target roles");
  if (seniority >= 80) strengths.push("Seniority appears aligned");
  if (job.is_remote) strengths.push(`Role is marked ${remoteType.replaceAll("_", " ")}`);
  if (skills.missing.length) gaps.push(`Not found in job text: ${skills.missing.slice(0, 8).join(", ")}`);
  if (title < 50) gaps.push("Job title has weak overlap with target titles");
  if (seniority < 50) gaps.push("Seniority may be materially different");
  if (location.blocker) blockers.push(location.blocker);
  if (employmentBlocker) blockers.push(employmentBlocker);
  if (timezone.note) gaps.push(timezone.note);
  if (timezone.blocker) blockers.push(timezone.blocker);
  if (currencyMismatch) gaps.push(`Salary currency differs from candidate expectation (${jobCurrency} vs ${expectedCurrency}); no currency conversion applied`);
  if (salaryPeriodMismatch) gaps.push(`Salary period differs (${jobPeriod} vs ${expectedPeriod}); values were not compared`);
  else if (salaryPeriodUnknown && job.salary_min !== null && job.salary_min !== undefined) {
    gaps.push(`Salary period is missing from the posting; values were not compared to ${expectedPeriod} expectation`);
  }
  if (blockers.length) gaps.push(...blockers);
  return { score: blockers.length ? Math.min(score, 49) : score, deterministic_score: score, breakdown, strengths, gaps, blockers, matched_skills: skills.matched, missing_skills: skills.missing };
}
