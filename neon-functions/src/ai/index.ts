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

import { getSql } from "../db.js";
import { callProvider, providersFromEnv } from "./providers.js";
import type { AiOutput, AiProviderName, AiPurpose } from "./types.js";

export type { AiOutput, AiProviderName, AiPurpose } from "./types.js";

/**
 * Provider failover shared by matching, resume bootstrap, cover letters, QA and autofill.
 * Provider failures are logged without secrets or request bodies. A caller should validate
 * structured JSON output against its own schema before persisting it.
 */
export async function generateWithFallback(
  purpose: AiPurpose,
  system: string,
  user: string,
  maxTokens = 1_400,
): Promise<AiOutput> {
  const providers = providersFromEnv();
  if (!providers.length) throw new Error("No AI provider configured; set at least one supported provider key");
  const sql = getSql();
  const providerNames = providers.map((provider) => provider.name);
  const healthRows = (await sql.query(
    "SELECT provider,circuit_open_until FROM ai_provider_health WHERE provider=ANY($1::text[])",
    [providerNames],
  ).catch(() => [])) as Array<{ provider: string; circuit_open_until: string | null }>;
  const circuitState = new Map(healthRows.map((row) => [row.provider, row.circuit_open_until]));
  const now = Date.now();
  const available = providers.filter((provider) => {
    const openUntil = circuitState.get(provider.name);
    return !openUntil || new Date(openUntil).getTime() <= now;
  });
  /* When every circuit is open, probe the provider with the earliest expiry rather than failing closed. */
  const ordered = available.length ? available : providers.slice().sort((left, right) => {
    const a = circuitState.get(left.name);
    const b = circuitState.get(right.name);
    return (a ? new Date(a).getTime() : 0) - (b ? new Date(b).getTime() : 0);
  }).slice(0, 1);

  const failures: string[] = [];
  for (const provider of ordered) {
    const started = Date.now();
    try {
      const text = await callProvider(provider, system, user, maxTokens);
      const latency = Date.now() - started;
      await Promise.all([
        sql.query(
          `INSERT INTO ai_provider_events (purpose,provider,model,outcome,latency_ms,input_chars,output_chars)
           VALUES ($1,$2,$3,'success',$4,$5,$6)`,
          [purpose, provider.name, provider.model, latency, system.length + user.length, text.length],
        ).catch(() => undefined),
        sql.query(
          `INSERT INTO ai_provider_health (provider,consecutive_failures,circuit_open_until,last_success_at,last_error_code,average_latency_ms)
           VALUES ($1,0,NULL,NOW(),NULL,$2)
           ON CONFLICT (provider) DO UPDATE SET consecutive_failures=0,circuit_open_until=NULL,
             last_success_at=NOW(),last_error_code=NULL,
             average_latency_ms=CASE WHEN ai_provider_health.average_latency_ms IS NULL THEN EXCLUDED.average_latency_ms
               ELSE ROUND((ai_provider_health.average_latency_ms*0.7)+(EXCLUDED.average_latency_ms*0.3))::integer END,
             updated_at=NOW()`,
          [provider.name, latency],
        ).catch(() => undefined),
      ]);
      return { text, provider: provider.name, model: provider.model, latency_ms: latency };
    } catch (error) {
      const latency = Date.now() - started;
      const message = error instanceof Error ? error.message : "unknown provider error";
      const code = /provider_http_(\d+)/.exec(message)?.[1]
        || (message.includes("abort") || message.toLowerCase().includes("timeout") ? "TIMEOUT" : "PROVIDER_ERROR");
      failures.push(`${provider.name}:${code}`);
      await Promise.all([
        sql.query(
          `INSERT INTO ai_provider_events (purpose,provider,model,outcome,latency_ms,input_chars,error_code)
           VALUES ($1,$2,$3,'error',$4,$5,$6)`,
          [purpose, provider.name, provider.model, latency, system.length + user.length, code],
        ).catch(() => undefined),
        sql.query(
          `INSERT INTO ai_provider_health (provider,consecutive_failures,circuit_open_until,last_failure_at,last_error_code)
           VALUES ($1,1,CASE WHEN 1 >= 3 THEN NOW()+INTERVAL '5 minutes' ELSE NULL END,NOW(),$2)
           ON CONFLICT (provider) DO UPDATE SET
             consecutive_failures=ai_provider_health.consecutive_failures+1,
             circuit_open_until=CASE WHEN ai_provider_health.consecutive_failures+1 >= 3
               THEN NOW()+INTERVAL '5 minutes' ELSE ai_provider_health.circuit_open_until END,
             last_failure_at=NOW(),last_error_code=EXCLUDED.last_error_code,updated_at=NOW()`,
          [provider.name, code],
        ).catch(() => undefined),
      ]);
    }
  }
  throw new Error(`All available AI providers failed (${failures.join(", ") || "provider circuits open"})`);
}

export function parseJsonCompletion(text: string): Record<string, unknown> {
  const cleaned = text.replace(/<think>[\s\S]*?<\/think>/gi, "").replace(/```(?:json)?/gi, "").trim();
  try {
    const parsed: unknown = JSON.parse(cleaned);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
  } catch { /* extract a top-level JSON object below */ }
  const start = cleaned.indexOf("{");
  const end = cleaned.lastIndexOf("}");
  if (start >= 0 && end > start) {
    const parsed: unknown = JSON.parse(cleaned.slice(start, end + 1));
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
  }
  throw new Error("AI completion did not contain a valid JSON object");
}

export function aiAvailable(): boolean {
  return providersFromEnv().length > 0;
}
