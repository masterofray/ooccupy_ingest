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

import { candidateCountryCodes, contains, explicitGeoRestriction, normalize, structuredCountryCodes, timezoneOffset } from "./helpers.js";
import type { CandidateProfile, JobForMatch } from "./types.js";

export function scoreSkills(profile: CandidateProfile, job: JobForMatch): { score: number; matched: string[]; missing: string[] } {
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

export function scoreTitle(profile: CandidateProfile, job: JobForMatch): number {
  const title = normalize(job.title);
  const targets = profile.target_titles || [];
  if (!targets.length) return 65;
  if (targets.some((target) => normalize(target) === title)) return 100;
  if (targets.some((target) => title.includes(normalize(target)) || normalize(target).includes(title))) return 85;
  const titleTokens = new Set(title.split(" "));
  const overlap = targets.map((target) => normalize(target).split(" ").filter((token) => token.length > 2 && titleTokens.has(token)).length);
  return Math.min(75, Math.round((Math.max(0, ...overlap) / Math.max(1, ...targets.map((target) => normalize(target).split(" ").length))) * 100));
}

export function scoreSeniority(profile: CandidateProfile, job: JobForMatch): number {
  const levels = ["intern", "junior", "entry", "mid", "senior", "lead", "staff", "principal", "manager", "director"];
  const candidateLevel = normalize(profile.seniority || "");
  const jobLevel = normalize(job.seniority || job.title);
  const candidate = levels.findIndex((level) => candidateLevel.includes(level));
  const role = levels.findIndex((level) => jobLevel.includes(level));
  if (candidate < 0 || role < 0) return 65;
  const distance = Math.abs(candidate - role);
  return distance === 0 ? 100 : distance === 1 ? 80 : distance === 2 ? 55 : 25;
}

export function scoreLocation(profile: CandidateProfile, job: JobForMatch): { score: number; blocker?: string } {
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

export function scoreTimezone(profile: CandidateProfile, job: JobForMatch): { score: number; note?: string; blocker?: string } {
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
