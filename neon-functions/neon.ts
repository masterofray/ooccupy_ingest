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


import { defineConfig } from "@neon/config/v1";

export default defineConfig({
  functions: {
    jobingest: {
      name: "ooccupy-data-engine ingestion and applier assistant API",
      source: "./src/index.ts",
      env: {
        INGEST_API_KEY: { value: process.env.INGEST_API_KEY, required: true },
        APPLIER_API_KEY: { value: process.env.APPLIER_API_KEY, required: true },
        AI_PROVIDER_ORDER: { value: process.env.AI_PROVIDER_ORDER || "openrouter,gemini,grok,cloudflare,colab,kaggle", required: false },
        OPENROUTER_API_KEY: { value: process.env.OPENROUTER_API_KEY, required: false },
        OPENROUTER_MODEL: { value: process.env.OPENROUTER_MODEL, required: false },
        GEMINI_API_KEY: { value: process.env.GEMINI_API_KEY, required: false },
        GEMINI_MODEL: { value: process.env.GEMINI_MODEL, required: false },
        XAI_API_KEY: { value: process.env.XAI_API_KEY, required: false },
        XAI_MODEL: { value: process.env.XAI_MODEL, required: false },
        CLOUDFLARE_ACCOUNT_ID: { value: process.env.CLOUDFLARE_ACCOUNT_ID, required: false },
        CLOUDFLARE_API_TOKEN: { value: process.env.CLOUDFLARE_API_TOKEN, required: false },
        CLOUDFLARE_MODEL: { value: process.env.CLOUDFLARE_MODEL, required: false },
        COLAB_API_URL: { value: process.env.COLAB_API_URL, required: false },
        COLAB_API_KEY: { value: process.env.COLAB_API_KEY, required: false },
        COLAB_MODEL: { value: process.env.COLAB_MODEL, required: false },
        KAGGLE_API_URL: { value: process.env.KAGGLE_API_URL, required: false },
        KAGGLE_API_KEY: { value: process.env.KAGGLE_API_KEY, required: false },
        KAGGLE_MODEL: { value: process.env.KAGGLE_MODEL, required: false },
        AI_TIMEOUT_MS: { value: process.env.AI_TIMEOUT_MS || "28000", required: false },
        DIGEST_AI_LIMIT: { value: process.env.DIGEST_AI_LIMIT || "12", required: false },
        DIGEST_AI_CONCURRENCY: { value: process.env.DIGEST_AI_CONCURRENCY || "3", required: false },
        TELEGRAM_BOT_TOKEN: { value: process.env.TELEGRAM_BOT_TOKEN, required: false },
        TELEGRAM_CHAT_ID: { value: process.env.TELEGRAM_CHAT_ID, required: false },
        FRONTEND_URL: { value: process.env.FRONTEND_URL, required: false },
      },
    },
  },
});
