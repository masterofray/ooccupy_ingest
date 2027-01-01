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

import type { AiProviderName, ProviderConfig } from "./types.js";

export const DEFAULT_MODELS: Record<AiProviderName, string> = {
  openrouter: "openai/gpt-4o-mini",
  gemini: "gemini-3.5-flash-lite",
  grok: "grok-3-mini",
  cloudflare: "@cf/meta/llama-3.1-8b-instruct",
  colab: "Qwen/Qwen3-8B-AWQ",
  kaggle: "Qwen/Qwen3-14B-AWQ",
};

export function normalizeOpenAiEndpoint(rawUrl: string): string {
  const trimmed = rawUrl.trim().replace(/\/+$/, "");
  if (trimmed.endsWith("/chat/completions")) return trimmed;
  if (trimmed.endsWith("/v1")) return `${trimmed}/chat/completions`;
  return `${trimmed}/v1/chat/completions`;
}

export function providersFromEnv(): ProviderConfig[] {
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

export function extractText(body: unknown): string {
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

export async function callProvider(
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
