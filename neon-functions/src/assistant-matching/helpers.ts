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

import type { CandidateProfile, JobForMatch } from "./types.js";

export const normalize = (value: string): string => value.toLowerCase().normalize("NFKD").replace(/[^a-z0-9+#.]+/g, " ").trim().replace(/\s+/g, " ");
export const contains = (haystack: string, needle: string): boolean => {
  const h = ` ${normalize(haystack)} `;
  const n = ` ${normalize(needle)} `;
  return Boolean(needle.trim()) && h.includes(n);
};

export function explicitGeoRestriction(job: JobForMatch): string | null {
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

export const countryAliases: Record<string, string> = {
  indonesia: "ID", singapore: "SG", malaysia: "MY", philippines: "PH", thailand: "TH",
  vietnam: "VN", japan: "JP", "south korea": "KR", korea: "KR", australia: "AU",
  "new zealand": "NZ", "united states": "US", usa: "US", us: "US",
  "united kingdom": "GB", uk: "GB", canada: "CA", germany: "DE", france: "FR",
  netherlands: "NL", india: "IN",
};

export function candidateCountryCodes(profile: CandidateProfile): Set<string> {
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

export function structuredCountryCodes(job: JobForMatch): string[] {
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

export function timezoneOffset(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value !== "string") return null;
  const match = /^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$/i.exec(value.trim());
  if (!match) return null;
  const hours = Number(match[2]);
  const minutes = Number(match[3] || "0");
  if (hours > 14 || minutes >= 60) return null;
  return (match[1] === "+" ? 1 : -1) * (hours + minutes / 60);
}

export function normalizeSalaryPeriod(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const key = value.toLowerCase().replace(/[^a-z]/g, "");
  const aliases: Record<string, string> = {
    hour: "hourly", hourly: "hourly", hr: "hourly", day: "daily", daily: "daily",
    week: "weekly", weekly: "weekly", month: "monthly", monthly: "monthly",
    year: "annual", yearly: "annual", annual: "annual", annually: "annual",
  };
  return aliases[key] || null;
}
