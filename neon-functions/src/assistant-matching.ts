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

const normalize = (value: string): string => value.toLowerCase().normalize("NFKD").replace(/[^a-z0-9+#.]+/g, " ").trim().replace(/\s+/g, " ");
const contains = (haystack: string, needle: string): boolean => {
  const h = ` ${normalize(haystack)} `;
  const n = ` ${normalize(needle)} `;
  return Boolean(needle.trim()) && h.includes(n);
};

function scoreSkills(profile: CandidateProfile, job: JobForMatch): { score: number; matched: string[]; missing: string[] } {
  const description = `${job.title} ${job.description} ${(job.tags || []).join(" ")}`;
  const weights = new Map<string, { skill: string; weight: number }>();
  const candidates = [
    ...(profile.anchor_skill ? [{ skill: profile.anchor_skill, weight: 3 }] : []),
    ...(profile.primary_skills || []).map((skill) => ({ skill, weight: 2 })),
    ...(profile.secondary_skills || []).map((skill) => ({ skill, weight: 1 })),
  ];
  for (const item of candidates) {
    const key = normalize(item.skill);
    const existing = weights.get(key);
    if (key && (!existing || item.weight > existing.weight)) weights.set(key, item);
  }
  const weighted = [...weights.values()];
  const total = weighted.reduce((sum, item) => sum + item.weight, 0);
  if (!total) return { score: 50, matched: [], missing: [] };
  const matched = weighted.filter((item) => contains(description, item.skill)).map((item) => item.skill);
  const earned = weighted.filter((item) => contains(description, item.skill)).reduce((sum, item) => sum + item.weight, 0);
  return {
    score: Math.round((earned / total) * 100),
    matched,
    missing: weighted.filter((item) => !contains(description, item.skill)).map((item) => item.skill),
  };
}

function scoreTitle(profile: CandidateProfile, job: JobForMatch): number {
  const title = normalize(job.title);
  const targets = profile.target_titles || [];
  if (!targets.length) return 65;
  if (targets.some((target) => normalize(target) === title)) return 100;
  if (targets.some((target) => title.includes(normalize(target)) || normalize(target).includes(title))) return 85;
  const titleTokens = new Set(title.split(" "));
  const overlap = targets.map((target) => normalize(target).split(" ").filter((token) => token.length > 2 && titleTokens.has(token)).length);
  return Math.min(75, Math.round((Math.max(0, ...overlap) / Math.max(1, ...targets.map((target) => normalize(target).split(" ").length))) * 100));
}

function scoreSeniority(profile: CandidateProfile, job: JobForMatch): number {
  const levels = ["intern", "junior", "entry", "mid", "senior", "lead", "staff", "principal", "manager", "director"];
  const candidateLevel = normalize(profile.seniority || "");
  const jobLevel = normalize(job.seniority || job.title);
  const candidate = levels.findIndex((level) => candidateLevel.includes(level));
  const role = levels.findIndex((level) => jobLevel.includes(level));
  if (candidate < 0 || role < 0) return 65;
  const distance = Math.abs(candidate - role);
  return distance === 0 ? 100 : distance === 1 ? 80 : distance === 2 ? 55 : 25;
}

function explicitGeoRestriction(job: JobForMatch): string | null {
  const text = `${job.location} ${job.description.slice(0, 8_000)}`;
  const patterns = [
    /\b(?:us|u\.s\.|united states)(?:[- ]only| based only| residents only)\b/i,
    /\b(?:uk|u\.k\.|united kingdom)(?:[- ]only| based only| residents only)\b/i,
    /\b(?:canada|australia|india|europe)(?:[- ]only| based only| residents only)\b/i,
    /\bmust be (?:located|based|resident) in ([a-z][a-z .-]{1,40})/i,
    /\bonly (?:accepting|considering) candidates (?:who are )?(?:located|based) in ([a-z][a-z .-]{1,40})/i,
  ];
  for (const pattern of patterns) {
    const match = pattern.exec(text);
    if (match) return (match[1] || match[0]).trim().replace(/[ .,-]+$/, "");
  }
  return null;
}

const countryAliases: Record<string, string> = {
  indonesia: "ID", singapore: "SG", malaysia: "MY", philippines: "PH", thailand: "TH",
  vietnam: "VN", japan: "JP", "south korea": "KR", korea: "KR", australia: "AU",
  "new zealand": "NZ", "united states": "US", usa: "US", us: "US",
  "united kingdom": "GB", uk: "GB", canada: "CA", germany: "DE", france: "FR",
  netherlands: "NL", india: "IN",
};

function candidateCountryCodes(profile: CandidateProfile): Set<string> {
  const preferences = profile.preferences || {};
  const rawValues: unknown[] = [profile.country, preferences.country_code];
  for (const key of ["allowed_country_codes", "allowed_countries"]) {
    const value = preferences[key];
    if (Array.isArray(value)) rawValues.push(...value);
    else if (typeof value === "string") rawValues.push(value);
  }
  const codes = new Set<string>();
  for (const raw of rawValues) {
    if (typeof raw !== "string") continue;
    const value = raw.trim().toLowerCase();
    if (/^[a-z]{2,3}$/.test(value)) codes.add(value.toUpperCase());
    if (countryAliases[value]) codes.add(countryAliases[value]);
    for (const [country, code] of Object.entries(countryAliases)) {
      if (value.includes(country)) codes.add(code);
    }
  }
  return codes;
}

function structuredCountryCodes(job: JobForMatch): string[] {
  const meta = job.raw_meta || {};
  const sourceCodes = meta.candidate_country_codes;
  const locations = meta.candidate_locations;
  const values = Array.isArray(sourceCodes) ? sourceCodes : typeof sourceCodes === "string" ? [sourceCodes] : [];
  const codes = new Set(values.filter((item): item is string => typeof item === "string").map((item) => item.toUpperCase()));
  if (!codes.size && Array.isArray(locations)) {
    for (const item of locations) {
      if (item && typeof item === "object" && "alpha2" in item && typeof item.alpha2 === "string") {
        codes.add(item.alpha2.toUpperCase());
      }
    }
  }
  return [...codes];
}

function scoreLocation(profile: CandidateProfile, job: JobForMatch): { score: number; blocker?: string } {
  const preferences = profile.preferences || {};
  const meta = job.raw_meta || {};
  const allowedCountries = Array.isArray(preferences.allowed_countries)
    ? preferences.allowed_countries.map(String).filter(Boolean) : [];
  const candidateGeo = [profile.country || "", profile.location || ""].filter(Boolean);
  const acceptedGeo = [...new Set([...candidateGeo, ...allowedCountries].filter(Boolean))];
  const isRemote = job.is_remote || /\b(remote|anywhere|work from home|distributed)\b/i.test(job.location);
  const policy = String(preferences.remote_policy || (preferences.remote_only ? "remote_only" : "anywhere")).toLowerCase();
  const remoteType = String(meta.remote_type || (isRemote ? "fully_remote" : "onsite")).toLowerCase();

  if (isRemote) {
    if (policy === "onsite_only") return { score: 10, blocker: "Candidate preference is onsite-only but the posting is remote" };
    if (policy === "remote_only" && ["hybrid", "onsite", "on_site"].includes(remoteType)) {
      return { score: 10, blocker: `Candidate requires fully remote work but the posting is marked ${remoteType}` };
    }
    const restrictedCodes = structuredCountryCodes(job);
    if (restrictedCodes.length && meta.worldwide_eligibility !== true) {
      const acceptedCodes = candidateCountryCodes(profile);
      if (acceptedCodes.size && restrictedCodes.some((code) => acceptedCodes.has(code))) return { score: 100 };
      if (acceptedCodes.size) {
        return { score: 20, blocker: `Remote job is restricted to ${restrictedCodes.join(", ")}; candidate allowlist is ${[...acceptedCodes].sort().join(", ")}` };
      }
      return { score: 45 };
    }
    const restriction = explicitGeoRestriction(job);
    if (restriction && !acceptedGeo.some((geo) => contains(restriction, geo))) {
      return { score: 20, blocker: `Remote role has an explicit geographic restriction that cannot be verified for this profile: ${restriction}` };
    }
    if (policy === "country" && acceptedGeo.length) {
      const posting = `${job.location} ${job.description.slice(0, 8_000)}`;
      if (acceptedGeo.some((geo) => contains(posting, geo))) return { score: 100 };
      if (meta.worldwide_eligibility === true || /\b(worldwide|global|anywhere|work from anywhere)\b/i.test(posting)) return { score: 95 };
      return { score: 45 };
    }
    if (policy === "anywhere") return { score: 100 };
    return { score: 65 };
  }

  if (policy === "remote_only") return { score: 10, blocker: "Candidate preference is remote-only but this role is not remote" };
  if (acceptedGeo.some((geo) => contains(job.location, geo))) return { score: 100 };
  if (preferences.requires_visa_sponsorship === true && !job.visa_sponsorship) {
    return { score: 10, blocker: "International onsite role has no explicit visa sponsorship signal" };
  }
  if (!candidateGeo.length) return { score: 65 };
  return { score: 35, blocker: "Role location differs from the candidate's stated location" };
}

function timezoneOffset(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value !== "string") return null;
  const match = /^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$/i.exec(value.trim());
  if (!match) return null;
  const hours = Number(match[2]);
  const minutes = Number(match[3] || "0");
  if (hours > 14 || minutes >= 60) return null;
  return (match[1] === "+" ? 1 : -1) * (hours + minutes / 60);
}

function scoreTimezone(profile: CandidateProfile, job: JobForMatch): { score: number; note?: string; blocker?: string } {
  const meta = job.raw_meta || {};
  const restrictions = Array.isArray(meta.timezone_restrictions)
    ? meta.timezone_restrictions : typeof meta.timezone_restrictions === "string" ? [meta.timezone_restrictions] : [];
  if (!restrictions.length || meta.timezone_open === true) return { score: 100 };
  const preferences = profile.preferences || {};
  const rawCandidates: unknown[] = [];
  for (const key of ["timezone_utc_offsets", "timezone_utc_offset", "timezone", "time_zone"]) {
    const value = preferences[key];
    if (Array.isArray(value)) rawCandidates.push(...value);
    else if (value !== undefined && value !== null) rawCandidates.push(value);
  }
  const candidates = new Set(rawCandidates.map(timezoneOffset).filter((item): item is number => item !== null));
  if (!candidates.size) return { score: 65, note: "Job has explicit timezone restrictions; candidate timezone preference is not configured" };
  const allowed = new Set(restrictions.map(timezoneOffset).filter((item): item is number => item !== null));
  if (!allowed.size) return { score: 65, note: "Job timezone restrictions could not be normalized; verify the source value" };
  if ([...candidates].some((offset) => allowed.has(offset))) return { score: 100 };
  const note = `Candidate timezone offset ${[...candidates].sort().join(", ")} does not overlap job restrictions ${[...allowed].sort().join(", ")}`;
  return preferences.strict_timezone === true ? { score: 0, note, blocker: note } : { score: 20, note };
}

function normalizeSalaryPeriod(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const key = value.toLowerCase().replace(/[^a-z]/g, "");
  const aliases: Record<string, string> = {
    hour: "hourly", hourly: "hourly", hr: "hourly", day: "daily", daily: "daily",
    week: "weekly", weekly: "weekly", month: "monthly", monthly: "monthly",
    year: "annual", yearly: "annual", annual: "annual", annually: "annual",
  };
  return aliases[key] || null;
}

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
