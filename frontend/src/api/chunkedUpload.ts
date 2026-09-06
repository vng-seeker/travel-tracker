/**
 * Resumable chunked file upload.
 *
 * Splits the file in fixed-size chunks (≈80 MB) and uploads them sequentially
 * via PATCH so the request body stays under Cloudflare's ~100 MB cap.
 *
 *   1. POST /api/trips/{tripId}/uploads      → upload_id + chunk_size
 *   2. PATCH /api/uploads/{id}               (Content-Range: bytes start-end/total)
 *      repeated until everything is sent
 *   3. POST /api/uploads/{id}/finalize       → backend moves the file & enqueues
 *
 * Resumption: we keep the (tripId, file-fingerprint) → upload_id mapping in
 * localStorage, so reloading the tab mid-upload finds the existing session,
 * fetches GET /api/uploads/{id} to see how many bytes already landed server-
 * side, and continues from there.
 *
 * The client is responsible for sending chunks IN ORDER (the server refuses
 * out-of-sequence PATCHes with 409). Within a chunk, axios's onUploadProgress
 * gives smooth per-byte feedback through the network stack — good enough for
 * a progress bar that "moves" the whole time.
 */
import api from "./client";

const STORAGE_PREFIX = "mn_upload:v1:";

export type UploadProgress = {
  sent: number;        // bytes the server has acknowledged
  total: number;       // file size
  rateBps: number;     // bytes/sec, computed over recent activity
  etaSeconds: number;  // estimated time remaining
};

export type UploadStatus = {
  upload_id: string;
  filename: string;
  total_size: number;
  received: number;
  chunk_size: number;
  status: "in_progress" | "complete" | "failed" | string;
  kind: string;
  skip_ai: boolean;
};

export class UploadCancelledError extends Error {
  constructor() {
    super("Upload annulé");
    this.name = "UploadCancelledError";
  }
}

function fingerprint(tripId: number, file: File): string {
  return `${STORAGE_PREFIX}${tripId}:${file.name}:${file.size}:${file.lastModified}`;
}

function loadResumeId(tripId: number, file: File): string | null {
  try {
    return localStorage.getItem(fingerprint(tripId, file));
  } catch {
    return null;
  }
}

function saveResumeId(tripId: number, file: File, uploadId: string): void {
  try {
    localStorage.setItem(fingerprint(tripId, file), uploadId);
  } catch {
    // localStorage full or disabled — non-fatal, we just lose page-reload resume.
  }
}

function clearResumeId(tripId: number, file: File): void {
  try {
    localStorage.removeItem(fingerprint(tripId, file));
  } catch {
    // ignore
  }
}

/**
 * Garbage-collect resume entries that point at uploads the server no longer
 * knows about (cancelled, GC'd, or completed elsewhere). Cheap to call on
 * mount.
 */
export function pruneStaleResumeEntries(knownIds: Set<string>): void {
  try {
    const toRemove: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key?.startsWith(STORAGE_PREFIX)) continue;
      const id = localStorage.getItem(key);
      if (id && !knownIds.has(id)) toRemove.push(key);
    }
    toRemove.forEach((k) => localStorage.removeItem(k));
  } catch {
    // ignore
  }
}

type UploadOpts = {
  tripId: number;
  skipAi: boolean;
  folderId?: number | null;
  onProgress?: (p: UploadProgress) => void;
  signal?: AbortSignal;
};

/**
 * Upload `file` as a ZIP, with resumable chunks. Returns when the server has
 * accepted the file and queued it for extraction.
 */
export async function chunkedUploadZip(file: File, opts: UploadOpts): Promise<void> {
  // ── Resume? Pick up an in-flight session for this exact file ───────────
  let uploadId: string | null = loadResumeId(opts.tripId, file);
  let chunkSize = 0;
  let received = 0;

  if (uploadId) {
    try {
      const { data } = await api.get<UploadStatus>(`/api/uploads/${uploadId}`);
      if (
        data.status === "in_progress" &&
        data.total_size === file.size &&
        data.filename === file.name
      ) {
        chunkSize = data.chunk_size;
        received = data.received;
      } else {
        uploadId = null; // stale or mismatched — start fresh
        clearResumeId(opts.tripId, file);
      }
    } catch {
      uploadId = null;
      clearResumeId(opts.tripId, file);
    }
  }

  // ── Init a new upload session ─────────────────────────────────────────
  if (!uploadId) {
    const { data } = await api.post<UploadStatus>(
      `/api/trips/${opts.tripId}/uploads`,
      {
        filename: file.name,
        total_size: file.size,
        kind: "zip",
        skip_ai: opts.skipAi,
        folder_id: opts.folderId ?? null,
      }
    );
    uploadId = data.upload_id;
    chunkSize = data.chunk_size;
    received = data.received;
    saveResumeId(opts.tripId, file, uploadId);
  }

  // ── Push chunks sequentially ──────────────────────────────────────────
  const total = file.size;
  const startedAt = performance.now();
  let bytesSinceStart = 0;

  const emit = (sent: number) => {
    if (!opts.onProgress) return;
    const elapsed = (performance.now() - startedAt) / 1000;
    const rateBps = elapsed > 0.5 ? bytesSinceStart / elapsed : 0;
    const remaining = total - sent;
    const etaSeconds = rateBps > 0 ? remaining / rateBps : Infinity;
    opts.onProgress({ sent, total, rateBps, etaSeconds });
  };

  emit(received);

  // Transient network errors (Cloudflare killing the connection mid-chunk,
  // a brief wifi blip…) are the normal case for multi-GB uploads. We retry
  // each chunk a bunch of times with backoff before giving up.
  const MAX_CHUNK_RETRIES = 8;

  while (received < total) {
    if (opts.signal?.aborted) throw new UploadCancelledError();

    const end = Math.min(received + chunkSize, total);
    const blob = file.slice(received, end);
    const range = `bytes ${received}-${end - 1}/${total}`;
    const chunkStart = received;

    let attempt = 0;
    let lastErr: unknown = null;
    while (attempt < MAX_CHUNK_RETRIES) {
      if (opts.signal?.aborted) throw new UploadCancelledError();
      try {
        const { data } = await api.patch<UploadStatus>(
          `/api/uploads/${uploadId}`,
          blob,
          {
            headers: {
              "Content-Type": "application/octet-stream",
              "Content-Range": range,
            },
            signal: opts.signal,
            timeout: 5 * 60 * 1000, // 5 min — well above a 10 MB chunk's transit time
            onUploadProgress: (e) => {
              if (e.loaded != null) {
                emit(chunkStart + Math.min(e.loaded, end - chunkStart));
              }
            },
          }
        );
        bytesSinceStart += data.received - received;
        received = data.received;
        emit(received);
        lastErr = null;
        break;
      } catch (err: unknown) {
        if (opts.signal?.aborted) throw new UploadCancelledError();
        lastErr = err;

        // Resync with the server: even on a "failed" PATCH, some bytes may
        // have landed before the disconnect (and the next retry needs to
        // know that).
        try {
          const { data } = await api.get<UploadStatus>(`/api/uploads/${uploadId}`);
          if (data.received !== received) {
            bytesSinceStart += data.received - received;
            received = data.received;
            emit(received);
            // Server moved forward enough that we don't need this chunk
            // anymore — restart the outer loop to recompute the next chunk.
            if (data.received >= end) {
              lastErr = null;
              break;
            }
          }
        } catch {
          // GET also failed — back off and try the PATCH again.
        }

        attempt += 1;
        if (attempt >= MAX_CHUNK_RETRIES) break;
        // Exponential backoff capped at 30 s, so a sustained outage doesn't
        // hammer the server.
        const wait = Math.min(30_000, 1_000 * 2 ** (attempt - 1));
        await new Promise((r) => setTimeout(r, wait));
      }
    }
    if (lastErr) throw lastErr;
  }

  // ── Finalize ──────────────────────────────────────────────────────────
  await api.post(`/api/uploads/${uploadId}/finalize`, {});
  clearResumeId(opts.tripId, file);
}
