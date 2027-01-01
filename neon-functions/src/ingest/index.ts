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

import { jsonResponse } from "../auth.js";
import { getSql } from "../db.js";
import {
  buildJobsByField,
  buildSourceHealthParams,
  buildSourceQualityParams,
  INGEST_MAIN_SQL,
  SOURCE_HEALTH_SQL,
  SOURCE_QUALITY_SQL,
} from "./queries.js";
import { MAX_TX_RETRIES, type MetricRow } from "./types.js";
import {
  buildRequestHash,
  describeCandidate,
  metricsResponse,
  parseAndValidateBatch,
  parseIntSafe,
  validateRequestHeaders,
} from "./validation.js";

export type { CandidateInfo, MetricRow, RejectedJob, ValidatedBatch } from "./types.js";
export {
  buildRequestHash,
  describeCandidate,
  metricsResponse,
  parseAndValidateBatch,
  parseIntSafe,
  validateRequestHeaders,
};

/**
 * Mengekstrak kode PostgreSQL SQLSTATE dari objek error database secara aman.
 *
 * @param error Objek error yang ditangkap dari blok catch.
 * @returns Kode SQLSTATE (contoh: `'40001'`) atau `'unknown'`.
 */
export function extractSqlState(error: unknown): string {
  return error && typeof error === "object" && "code" in error
    ? String((error as { code: unknown }).code)
    : "unknown";
}

/**
 * Menentukan apakah error SQLSTATE bersifat sementara dan aman untuk di-retry.
 * Mencakup serialization failure (`40001`), deadlock (`40P01`), koneksi (`08xxx`), dan shutdown (`57xxx`).
 *
 * @param code Kode PostgreSQL SQLSTATE.
 * @returns `true` jika layak dilakukan retry otomatis.
 */
export function isRetryableSqlState(code: string): boolean {
  return ["40001", "40P01"].includes(code) || code.startsWith("08") || code.startsWith("57");
}

/**
 * Menunggu sejumlah milidetik secara asinkron untuk jeda backoff antar percobaan ulang.
 *
 * @param ms Durasi jeda dalam milidetik.
 */
function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Membaca hasil audit `ingestion_runs` berdasarkan `idempotency_key` untuk replay atau failover race condition.
 *
 * @param sql Instance client Neon serverless.
 * @param idempotencyKey Nilai header `Idempotency-Key`.
 * @returns Baris metrik yang sudah tersimpan atau `null` jika belum ada.
 */
async function findCommittedRun(sql: ReturnType<typeof getSql>, idempotencyKey: string): Promise<MetricRow | null> {
  const rows = await sql.query(
    `SELECT run_id,request_hash,received_count,inserted_count,updated_count,skipped_duplicates,
            skipped_applied,deleted_expired,maintenance_deleted_count,dead_letters_written,
            failed_count,observations_recorded
     FROM ingestion_runs WHERE idempotency_key=$1 LIMIT 1`,
    [idempotencyKey],
  );
  return (rows[0] as MetricRow | undefined) ?? null;
}

/**
 * Endpoint `POST /ingest`.
 * Menjalankan dedup 7 hari, reaktivasi URL, observasi sumber, pembersihan retensi,
 * pembaruan circuit-breaker sumber, dan penulisan audit dalam satu transaksi `Serializable`.
 *
 * Dilengkapi dua failover otomatis:
 * 1. Retry transaksi (maks. 2x dengan backoff) pada error sementara (`40001`, `40P01`, `08xxx`, `57xxx`).
 * 2. Penanganan race condition `23505` pada `idempotency_key`: mengembalikan replay commit yang sudah ada.
 *
 * @param request HTTP Request masuk ke endpoint `/ingest`.
 * @returns Objek `Response` HTTP berisi metrik ingestion atau detail error ter-sanitasi.
 */
export async function postIngest(request: Request): Promise<Response> {
  const headerCheck = validateRequestHeaders(request);
  if (!headerCheck.ok) return headerCheck.response;
  const { idempotencyKey } = headerCheck;

  const bodyCheck = await parseAndValidateBatch(request);
  if (!bodyCheck.ok) return bodyCheck.response;
  const { rejected, ...batchPayload } = bodyCheck.batch;
  const { jobs, source_metrics: sourceMetrics, source_errors: sourceErrors } = batchPayload;

  const started     = Date.now();
  const requestHash = buildRequestHash(batchPayload);

  try {
    const sql = getSql();

    // Cek idempotensi lebih awal agar retry HTTP tidak mengeksekusi transaksi dua kali
    const previous = await findCommittedRun(sql, idempotencyKey);
    if (previous) {
      if (previous.request_hash !== requestHash) {
        return jsonResponse({ error: "Idempotency-Key was already used with a different request body" }, 409);
      }
      return metricsResponse(previous, true, rejected);
    }

    const jobsByField = buildJobsByField(jobs);

    // Failover loop: ulang transaksi otomatis untuk error SQL sementara
    for (let attempt = 0; attempt <= MAX_TX_RETRIES; attempt += 1) {
      try {
        const ingestStatement = sql.query(INGEST_MAIN_SQL, [
          ...jobsByField,
          batchPayload.run_trigger,
          jobs.length,
          sourceErrors.length,
          JSON.stringify(sourceErrors),
          Math.max(0, Date.now() - started),
          idempotencyKey,
          requestHash,
          sourceErrors.map((item) => item.source),
          sourceErrors.map((item) => item.error),
        ]);
        const healthStatement = sql.query(SOURCE_HEALTH_SQL, buildSourceHealthParams(sourceMetrics));
        const qualityStatement = sql.query(
          SOURCE_QUALITY_SQL,
          buildSourceQualityParams(idempotencyKey, sourceMetrics),
        );

        const [ingestRows] = await sql.transaction(
          [ingestStatement, healthStatement, qualityStatement],
          { isolationLevel: "Serializable" },
        );
        const result = ingestRows[0] as MetricRow | undefined;
        if (!result) {
          return jsonResponse({ error: "Ingestion transaction returned no audit result" }, 500);
        }
        return metricsResponse(result, false, rejected);
      } catch (txError) {
        const code = extractSqlState(txError);

        // Failover race condition: request paralel dengan Idempotency-Key sama sudah commit duluan
        if (code === "23505") {
          const committed = await findCommittedRun(sql, idempotencyKey);
          if (committed) {
            if (committed.request_hash !== requestHash) {
              return jsonResponse({ error: "Idempotency-Key was already used with a different request body" }, 409);
            }
            return metricsResponse(committed, true, rejected);
          }
        }

        if (isRetryableSqlState(code) && attempt < MAX_TX_RETRIES) {
          const backoffMs = 200 * (attempt + 1);
          console.warn("ingest transient SQL error; retrying", {
            code,
            attempt: attempt + 1,
            backoff_ms: backoffMs,
            idempotency_key_prefix: idempotencyKey.slice(0, 8),
          });
          await sleep(backoffMs);
          continue;
        }
        throw txError;
      }
    }

    return jsonResponse({ error: "Ingestion transaction exhausted retries" }, 500);
  } catch (error) {
    const code = extractSqlState(error);
    console.error("ingest transaction failed", { code, idempotency_key_prefix: idempotencyKey.slice(0, 8) });
    return jsonResponse({
      error    : "Ingestion transaction failed",
      sqlstate : code,
      retryable: isRetryableSqlState(code),
    }, 500);
  }
}
