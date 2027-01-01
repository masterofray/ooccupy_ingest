/*
__________________________________________
author     = "Aryanto"
copyright  = "Copyright 2026, Masterofray/OOccupy"
credits    = ["aryanto"]
version    = "1.3.0"
email      = "aryanto.dandan@gmail.com"
status     = "Development"
created    = "2026-11-24"
__________________________________________
*/

import { createHash } from "node:crypto";
import { isAuthorized, jsonResponse, unauthorizedResponse } from "../auth.js";
import { ingestEnvelopeSchema, jobPayloadSchema, type JobPayload } from "../schema.js";
import {
  IDEMPOTENCY_PATTERN,
  MAX_BODY_BYTES,
  type CandidateInfo,
  type MetricRow,
  type RejectedJob,
  type ValidatedBatch,
} from "./types.js";

/**
 * Mengonversi nilai sembarang ke bilangan bulat aman (fallback `0` jika NaN/Infinity).
 *
 * @param value Nilai mentah dari kolom hasil query database.
 * @returns Bilangan bulat ter-truncasi atau `0`.
 */
export function parseIntSafe(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? Math.trunc(parsed) : 0;
}

/**
 * Mengekstrak informasi `source` dan `url` secara aman dari payload mentah untuk log penolakan.
 * Memotong panjang string agar log tidak membesar atau memicu kebocoran data panjang.
 *
 * @param candidate Objek lowongan mentah sebelum lolos validasi Zod.
 * @returns Pasangan `{ source, url }` yang sudah dipangkas atau `null`.
 */
export function describeCandidate(candidate: unknown): CandidateInfo {
  const record = candidate && typeof candidate === "object"
    ? (candidate as Record<string, unknown>)
    : {};
  return {
    source: typeof record.source === "string" ? record.source.slice(0, 100) : null,
    url   : typeof record.url === "string"    ? record.url.slice(0, 300)    : null,
  };
}

/**
 * Membangun respons JSON terstandar berisi ringkasan metrik hasil ingestion.
 *
 * @param row Baris audit dari tabel `ingestion_runs`.
 * @param replay Bernilai `true` bila respons berasal dari replay idempoten.
 * @param rejected Daftar lowongan yang ditolak saat validasi per-baris.
 * @returns Objek `Response` HTTP 200 dengan payload JSON.
 */
export function metricsResponse(row: MetricRow, replay = false, rejected: RejectedJob[] = []): Response {
  return jsonResponse({
    rejected_invalid     : rejected.length,
    rejected_samples     : rejected.slice(0, 10),
    run_id               : row.run_id,
    received             : parseIntSafe(row.received_count),
    inserted             : parseIntSafe(row.inserted_count),
    updated              : parseIntSafe(row.updated_count),
    skipped_duplicates   : parseIntSafe(row.skipped_duplicates),
    skipped_applied      : parseIntSafe(row.skipped_applied),
    deleted_expired      : parseIntSafe(row.deleted_expired),
    maintenance_deleted  : parseIntSafe(row.maintenance_deleted_count),
    observations_recorded: parseIntSafe(row.observations_recorded),
    dead_letters_written : parseIntSafe(row.dead_letters_written),
    failed_sources       : parseIntSafe(row.failed_count),
    idempotent_replay    : replay,
  });
}

/**
 * Memvalidasi metode HTTP, autentikasi Bearer, batas Content-Length, dan header Idempotency-Key.
 *
 * @param request HTTP Request masuk ke endpoint `/ingest`.
 * @returns `idempotencyKey` yang valid, atau `Response` error HTTP (400/401/405/413).
 */
export function validateRequestHeaders(
  request: Request,
): { ok: true; idempotencyKey: string } | { ok: false; response: Response } {
  if (request.method !== "POST") {
    return { ok: false, response: jsonResponse({ error: "Method not allowed" }, 405) };
  }
  if (!isAuthorized(request)) {
    return { ok: false, response: unauthorizedResponse() };
  }

  // Failover guard: tolak lebih awal jika Content-Length melebihi batas 8 MiB
  const declaredLength = Number(request.headers.get("content-length") ?? "0");
  if (Number.isFinite(declaredLength) && declaredLength > MAX_BODY_BYTES) {
    return { ok: false, response: jsonResponse({ error: "Request body exceeds the 8 MiB limit" }, 413) };
  }

  const idempotencyKey = request.headers.get("idempotency-key")?.trim() || "";
  if (!IDEMPOTENCY_PATTERN.test(idempotencyKey)) {
    return { ok: false, response: jsonResponse({ error: "A valid Idempotency-Key header is required" }, 400) };
  }
  return { ok: true, idempotencyKey };
}

/**
 * Membaca body JSON, memvalidasi ukuran UTF-8 aktual, lalu memvalidasi setiap lowongan secara terpisah.
 * Pendekatan per-baris memastikan 1 baris rusak tidak membatalkan seluruh batch yang valid.
 *
 * @param request HTTP Request masuk.
 * @returns `ValidatedBatch` jika sukses, atau `Response` error HTTP (400/413).
 */
export async function parseAndValidateBatch(
  request: Request,
): Promise<{ ok: true; batch: ValidatedBatch } | { ok: false; response: Response }> {
  let rawBody: unknown;
  try {
    const bodyText = await request.text();
    if (new TextEncoder().encode(bodyText).byteLength > MAX_BODY_BYTES) {
      return { ok: false, response: jsonResponse({ error: "Request body exceeds the 8 MiB limit" }, 413) };
    }
    rawBody = JSON.parse(bodyText);
  } catch {
    return { ok: false, response: jsonResponse({ error: "Request body must be valid JSON" }, 400) };
  }

  const envelope = ingestEnvelopeSchema.safeParse(rawBody);
  if (!envelope.success) {
    return {
      ok: false,
      response: jsonResponse({
        error : "Invalid ingestion payload",
        issues: envelope.error.issues.map((issue) => ({ path: issue.path.join("."), message: issue.message })),
      }, 400),
    };
  }

  // Validasi per-lowongan: tangkap exception validator agar satu baris ekstrem tidak menghentikan batch
  const validJobs: JobPayload[] = [];
  const rejected: RejectedJob[] = [];
  envelope.data.jobs.forEach((candidate, index) => {
    let result: ReturnType<typeof jobPayloadSchema.safeParse>;
    try {
      result = jobPayloadSchema.safeParse(candidate);
    } catch (error) {
      rejected.push({
        index,
        ...describeCandidate(candidate),
        issues: [`validator error: ${String(error).slice(0, 120)}`],
      });
      return;
    }
    if (result.success) {
      validJobs.push(result.data);
    } else {
      rejected.push({
        index,
        ...describeCandidate(candidate),
        issues: result.error.issues.slice(0, 5).map((issue) => `${issue.path.join(".")}: ${issue.message}`),
      });
    }
  });

  if (rejected.length > 0) {
    console.warn("ingest rejected invalid jobs", { rejected: rejected.length, sample: rejected.slice(0, 3) });
  }

  return {
    ok: true,
    batch: {
      run_trigger   : envelope.data.run_trigger,
      jobs          : validJobs,
      source_metrics: envelope.data.source_metrics,
      source_errors : envelope.data.source_errors,
      rejected,
    },
  };
}

/**
 * Menghitung hash SHA-256 deterministik atas isi batch untuk mendeteksi konflik Idempotency-Key.
 *
 * @param batch Data batch yang sudah tervalidasi.
 * @returns Hash heksadesimal 64 karakter.
 */
export function buildRequestHash(batch: Omit<ValidatedBatch, "rejected">): string {
  return createHash("sha256").update(JSON.stringify(batch), "utf8").digest("hex");
}
