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
