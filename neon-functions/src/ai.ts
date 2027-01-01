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

import { getSql } from "./db.js";

export type AiPurpose = "profile-bootstrap" | "job-match" | "materials" | "application-answer" | "autofill" | "digest-summary";
export type AiProviderName = "openrouter" | "gemini" | "grok" | "cloudflare" | "colab" | "kaggle";

export interface AiOutput {
  text: string;
  provider: AiProviderName;
  model: string;
  latency_ms: number;
}

interface ProviderConfig {
  name: AiProviderName;
  key: string;
  model: string;
  endpoint: string;
  kind: "openai" | "gemini" | "cloudflare";
}

const DEFAULT_MODELS: Record<AiProviderName, string> = {
  openrouter: "openai/gpt-4o-mini",
  gemini: "gemini-3.5-flash-lite",
  grok: "grok-3-mini",
  cloudflare: "@cf/meta/llama-3.1-8b-instruct",
  colab: "Qwen/Qwen3-8B-AWQ",
  kaggle: "Qwen/Qwen3-14B-AWQ",
};

function normalizeOpenAiEndpoint(rawUrl: string): string {
  const trimmed = rawUrl.trim().replace(/\/+$/, "");
  if (trimmed.endsWith("/chat/completions")) return trimmed;
  if (trimmed.endsWith("/v1")) return `${trimmed}/chat/completions`;
  return `${trimmed}/v1/chat/completions`;
}

function providersFromEnv(): ProviderConfig[] {
  const configured: Record<AiProviderName, ProviderConfig | null> = {
    openrouter: process.env.OPENROUTER_API_KEY ? {
      name: "openrouter", key: process.env.OPENROUTER_API_KEY,
      model: process.env.OPENROUTER_MODEL || DEFAULT_MODELS.openrouter,
      endpoint: "https://openrouter.ai/api/v1/chat/completions", kind: "openai",
    } : null,
    gemini: process.env.GEMINI_API_KEY ? {
      name: "gemini", key: process.env.GEMINI_API_KEY,
      model: process.env.GEMINI_MODEL || DEFAULT_MODELS.gemini,
      endpoint: "https://generativelanguage.googleapis.com/v1beta/models", kind: "gemini",
    } : null,
    grok: process.env.XAI_API_KEY ? {
      name: "grok", key: process.env.XAI_API_KEY,
      model: process.env.XAI_MODEL || DEFAULT_MODELS.grok,
      endpoint: "https://api.x.ai/v1/chat/completions", kind: "openai",
    } : null,
    cloudflare: process.env.CLOUDFLARE_ACCOUNT_ID && process.env.CLOUDFLARE_API_TOKEN ? {
      name: "cloudflare", key: process.env.CLOUDFLARE_API_TOKEN,
      model: process.env.CLOUDFLARE_MODEL || DEFAULT_MODELS.cloudflare,
      endpoint: `https://api.cloudflare.com/client/v4/accounts/${process.env.CLOUDFLARE_ACCOUNT_ID}/ai/run`, kind: "cloudflare",
    } : null,
    colab: (process.env.COLAB_API_URL || process.env.OLLAMA_BASE_URL) ? {
      name: "colab",
      key: (process.env.VLLM_GATEWAY_TOKEN || process.env.OLLAMA_API_KEY || process.env.COLAB_API_KEY || "").trim(),
      model: process.env.COLAB_MODEL || process.env.OLLAMA_MODEL || DEFAULT_MODELS.colab,
      endpoint: normalizeOpenAiEndpoint(process.env.COLAB_API_URL || process.env.OLLAMA_BASE_URL || ""), kind: "openai",
    } : null,
    kaggle: (process.env.KAGGLE_API_URL || process.env.OLLAMA_BASE_URL) ? {
      name: "kaggle",
      key: (process.env.VLLM_GATEWAY_TOKEN || process.env.OLLAMA_API_KEY || process.env.KAGGLE_API_KEY || "").trim(),
      model: process.env.KAGGLE_MODEL || process.env.OLLAMA_MODEL || DEFAULT_MODELS.kaggle,
      endpoint: normalizeOpenAiEndpoint(process.env.KAGGLE_API_URL || process.env.OLLAMA_BASE_URL || ""), kind: "openai",
    } : null,
  };
  const requested = (process.env.AI_PROVIDER_ORDER || "openrouter,gemini,grok,cloudflare,colab,kaggle")
    .split(",").map((name) => name.trim().toLowerCase()) as AiProviderName[];
  const ordered: ProviderConfig[] = [];
  for (const name of requested) {
    const provider = configured[name];
    if (provider && !ordered.some((item) => item.name === provider.name)) ordered.push(provider);
  }
  return ordered;
}

function extractText(body: unknown): string {
  if (!body || typeof body !== "object") return "";
  const record = body as Record<string, unknown>;
  const choices = record.choices;
  if (Array.isArray(choices) && choices[0] && typeof choices[0] === "object") {
    const message = (choices[0] as Record<string, unknown>).message as Record<string, unknown> | undefined;
    if (typeof message?.content === "string") return message.content.trim();
  }
  const candidates = record.candidates;
  if (Array.isArray(candidates) && candidates[0] && typeof candidates[0] === "object") {
    const content = (candidates[0] as Record<string, unknown>).content as Record<string, unknown> | undefined;
    const parts = content?.parts;
    if (Array.isArray(parts)) return parts.map((part) => {
      if (part && typeof part === "object" && typeof (part as Record<string, unknown>).text === "string") {
        return (part as Record<string, unknown>).text as string;
      }
      return "";
    }).join("").trim();
  }
  if (typeof record.result === "object" && record.result !== null) {
    const response = (record.result as Record<string, unknown>).response;
    if (typeof response === "string") return response.trim();
  }
  if (typeof record.response === "string") return record.response.trim();
  return "";
}

async function callProvider(
  provider: ProviderConfig,
  system: string,
  user: string,
  maxTokens: number,
): Promise<string> {
  const controller = new AbortController();
  const timeoutConfigured = Number(process.env.AI_TIMEOUT_MS || 28_000);
  const timeoutMs = Number.isFinite(timeoutConfigured) ? Math.max(5_000, Math.min(120_000, timeoutConfigured)) : 28_000;
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    let response: Response;
    if (provider.kind === "gemini") {
      response = await fetch(`${provider.endpoint}/${encodeURIComponent(provider.model)}:generateContent?key=${encodeURIComponent(provider.key)}`, {
        method: "POST", signal: controller.signal,
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          systemInstruction: { parts: [{ text: system }] },
          contents: [{ role: "user", parts: [{ text: user }] }],
          generationConfig: { temperature: 0.2, maxOutputTokens: maxTokens, responseMimeType: "application/json" },
        }),
      });
    } else if (provider.kind === "cloudflare") {
      response = await fetch(`${provider.endpoint}/${encodeURIComponent(provider.model)}`, {
        method: "POST", signal: controller.signal,
        headers: { "content-type": "application/json", authorization: `Bearer ${provider.key}` },
        body: JSON.stringify({ messages: [{ role: "system", content: system }, { role: "user", content: user }], max_tokens: maxTokens, temperature: 0.2 }),
      });
    } else {
      const headers: Record<string, string> = { "content-type": "application/json" };
      if (provider.key) headers.authorization = `Bearer ${provider.key}`;
      response = await fetch(provider.endpoint, {
        method: "POST", signal: controller.signal,
        headers,
        body: JSON.stringify({ model: provider.model, messages: [{ role: "system", content: system }, { role: "user", content: user }], max_tokens: maxTokens, temperature: 0.2, response_format: { type: "json_object" } }),
      });
    }
    if (!response.ok) {
      /* Provider response bodies can echo prompts or identifiers; never persist them in errors. */
      throw new Error(`provider_http_${response.status}`);
    }
    const body: unknown = await response.json();
    const text = extractText(body);
    if (!text) throw new Error("provider returned an empty completion");
    return text;
  } finally {
    clearTimeout(timeout);
  }
}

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
