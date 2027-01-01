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

import type { JobPayload, SourceError, SourceMetric } from "../schema.js";

/** Batas maksimum ukuran body HTTP request (8 MiB) untuk melindungi memori serverless function. */
export const MAX_BODY_BYTES = 8 * 1024 * 1024;

/** Pola validasi header Idempotency-Key agar aman dari karakter berbahaya dan terlalu panjang. */
export const IDEMPOTENCY_PATTERN = /^[A-Za-z0-9._:-]{8,128}$/;

/** Jumlah maksimum percobaan ulang transaksi saat terjadi deadlock atau serialization failure. */
export const MAX_TX_RETRIES = 2;

/** Baris hasil metrik generik dari PostgreSQL. */
export type MetricRow = Record<string, unknown>;

/** Informasi ringkas lowongan yang gagal validasi per-baris (tidak menjatuhkan seluruh batch). */
export type RejectedJob = {
  index : number;
  source: string | null;
  url   : string | null;
  issues: string[];
};

/** Metadata identitas minimum dari kandidat payload mentah untuk keperluan log. */
export type CandidateInfo = {
  source: string | null;
  url   : string | null;
};

/** Hasil validasi envelope dan pemisahan lowongan valid vs ditolak. */
export type ValidatedBatch = {
  run_trigger   : string;
  jobs          : JobPayload[];
  source_metrics: SourceMetric[];
  source_errors : SourceError[];
  rejected      : RejectedJob[];
};
