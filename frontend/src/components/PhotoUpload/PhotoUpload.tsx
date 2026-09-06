import { useState, useCallback, useEffect, useRef } from "react";
import {
  Upload,
  ImagePlus,
  CheckCircle,
  AlertCircle,
  Loader2,
  Zap,
  WifiOff,
  Sparkles,
  Archive,
  X as XIcon,
} from "lucide-react";
import api from "../../api/client";
import {
  chunkedUploadZip,
  pruneStaleResumeEntries,
  type UploadProgress,
  type UploadStatus,
} from "../../api/chunkedUpload";
import type { Photo, Folder } from "../../types";
import { FolderPlus } from "lucide-react";
import { buildFolderTree } from "../../utils/folderTree";

interface UploadingFile {
  file: File;
  progress: number;
  status: "pending" | "uploading" | "done" | "error";
  result?: Photo;
  error?: string;
}

function formatBytes(n: number): string {
  if (!n || n < 0) return "0 o";
  if (n < 1024) return `${n} o`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(0)} Ko`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} Mo`;
  return `${(n / 1024 ** 3).toFixed(2)} Go`;
}

function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

interface Props {
  files: UploadingFile[];
  onAddFiles: (fileList: FileList) => void;
  onClearCompleted: () => void;
  skipAi: boolean;
  onToggleSkipAi: () => void;
  tripId: number;
  folders: Folder[];
  folderId: number | null;
  onChangeFolder: (id: number | null) => void;
  onCreateFolder: (name: string) => Promise<Folder | null>;
  onPhotosChanged: () => void;
}

export default function PhotoUpload({
  files,
  onAddFiles,
  onClearCompleted,
  skipAi,
  onToggleSkipAi,
  tripId,
  folders,
  folderId,
  onChangeFolder,
  onCreateFolder,
  onPhotosChanged,
}: Props) {
  const [isDragging, setIsDragging] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [analyzeResult, setAnalyzeResult] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // ZIP upload via the chunked/resumable API so Cloudflare's ~100 MB body cap
  // doesn't apply: the file is split client-side into ≤80 MB pieces, each
  // sent as its own PATCH, and the server reassembles. A dropped connection
  // or a tab reload resumes from the last acknowledged byte.
  const zipInputRef = useRef<HTMLInputElement>(null);
  type ZipJob = {
    name: string;
    size: number;
    sent: number;
    status: "queued" | "uploading" | "done" | "error" | "cancelled";
    rateBps: number;
    etaSeconds: number;
    error?: string;
    abort: AbortController;
  };
  const [zipJobs, setZipJobs] = useState<ZipJob[]>([]);
  const zipJobsRef = useRef<ZipJob[]>([]);
  useEffect(() => { zipJobsRef.current = zipJobs; }, [zipJobs]);
  const [zipPending, setZipPending] = useState<number>(0);

  const refreshZipStatus = useCallback(async () => {
    try {
      const { data } = await api.get<{ pending_for_trip: number; pending_total: number }>(
        `/api/trips/${tripId}/photos/zip-status`,
      );
      setZipPending(data.pending_for_trip);
    } catch {
      // ignore
    }
  }, [tripId]);

  const updateJob = useCallback((name: string, patch: Partial<ZipJob>) => {
    setZipJobs((prev) => prev.map((j) => (j.name === name ? { ...j, ...patch } : j)));
  }, []);

  // Sync localStorage with what the server still knows about — drops orphan
  // entries from previous sessions on this trip.
  useEffect(() => {
    (async () => {
      try {
        const { data } = await api.get<UploadStatus[]>(`/api/trips/${tripId}/uploads`);
        pruneStaleResumeEntries(new Set(data.map((u) => u.upload_id)));
      } catch {
        // ignore
      }
    })();
  }, [tripId]);

  const handleZipSelected = useCallback(
    async (fileList: FileList) => {
      const zips = Array.from(fileList).filter((f) => f.name.toLowerCase().endsWith(".zip"));
      if (zips.length === 0) return;

      const newJobs: ZipJob[] = zips.map((f) => ({
        name: f.name,
        size: f.size,
        sent: 0,
        status: "queued",
        rateBps: 0,
        etaSeconds: Infinity,
        abort: new AbortController(),
      }));
      setZipJobs((prev) => [...prev, ...newJobs]);

      // Upload one ZIP at a time so the progress bar represents a single
      // transfer (and the server's queue stays small).
      for (const file of zips) {
        const name = file.name;
        const abort = newJobs.find((j) => j.name === name)?.abort ?? new AbortController();
        updateJob(name, { status: "uploading" });
        try {
          await chunkedUploadZip(file, {
            tripId,
            skipAi,
            folderId,
            signal: abort.signal,
            onProgress: (p: UploadProgress) => {
              updateJob(name, { sent: p.sent, rateBps: p.rateBps, etaSeconds: p.etaSeconds });
            },
          });
          updateJob(name, { status: "done", sent: file.size });
          onPhotosChanged();
          refreshZipStatus();
        } catch (err: unknown) {
          const wasCancelled = (err as { name?: string })?.name === "UploadCancelledError" || abort.signal.aborted;
          const detail =
            (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
            (err instanceof Error ? err.message : "Upload interrompu");
          updateJob(name, {
            status: wasCancelled ? "cancelled" : "error",
            error: wasCancelled ? "Annulé" : detail,
          });
        }
      }
      if (zipInputRef.current) zipInputRef.current.value = "";
    },
    [tripId, skipAi, folderId, onPhotosChanged, refreshZipStatus, updateJob],
  );

  const cancelZipJob = useCallback((name: string) => {
    const job = zipJobsRef.current.find((j) => j.name === name);
    if (job) job.abort.abort();
  }, []);

  const clearFinishedZips = useCallback(() => {
    setZipJobs((prev) => prev.filter((j) => j.status !== "done" && j.status !== "cancelled" && j.status !== "error"));
  }, []);

  const handleDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      setIsDragging(false);
      if (e.dataTransfer.files.length) {
        onAddFiles(e.dataTransfer.files);
      }
    },
    [onAddFiles]
  );

  const handleAnalyzePending = async () => {
    setAnalyzing(true);
    setAnalyzeResult(null);
    try {
      const { data } = await api.post(`/api/trips/${tripId}/photos/analyze-pending`);
      setAnalyzeResult(data.message);
      onPhotosChanged();
    } catch {
      setAnalyzeResult("Erreur lors du lancement de l'analyse");
    } finally {
      setAnalyzing(false);
    }
  };

  const hasCompleted = files.some(
    (f) => f.status === "done" || f.status === "error"
  );

  const doneCount = files.filter((f) => f.status === "done").length;
  const totalCount = files.length;
  const pendingCount = files.filter(
    (f) => f.status === "pending" || f.status === "uploading"
  ).length;
  const isUploading = pendingCount > 0;

  const handleFolderSelect = async (value: string) => {
    if (value === "__new__") {
      const name = window.prompt("Nom du nouveau dossier :");
      if (name && name.trim()) {
        await onCreateFolder(name.trim());
      }
      return;
    }
    onChangeFolder(value === "" ? null : parseInt(value, 10));
  };

  return (
    <div className="space-y-4">
      {/* Destination folder */}
      <div className="bg-white rounded-xl border border-stone-200 p-4 shadow-sm">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-lg bg-emerald-50 text-emerald-600 flex items-center justify-center flex-shrink-0">
            <FolderPlus size={18} />
          </div>
          <div className="flex-1 min-w-0">
            <p className="text-sm font-medium text-stone-700">Dossier de destination</p>
            <p className="text-xs text-stone-400">Les photos (et ZIP) seront classées dans ce dossier.</p>
          </div>
          <select
            value={folderId ?? ""}
            onChange={(e) => handleFolderSelect(e.target.value)}
            className="px-3 py-2 rounded-lg border border-stone-200 text-sm text-stone-700 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none bg-white"
          >
            <option value="">Non classées</option>
            {buildFolderTree(folders).map((f) => (
              <option key={f.id} value={f.id}>{"— ".repeat(f.depth)}{f.name}</option>
            ))}
            <option value="__new__">+ Nouveau dossier…</option>
          </select>
        </div>
      </div>

      {/* Mode toggle */}
      <div className="bg-white rounded-xl border border-stone-200 p-4 shadow-sm">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            {skipAi ? (
              <div className="w-9 h-9 rounded-lg bg-stone-100 flex items-center justify-center">
                <WifiOff size={18} className="text-stone-500" />
              </div>
            ) : (
              <div className="w-9 h-9 rounded-lg bg-amber-100 flex items-center justify-center">
                <Zap size={18} className="text-amber-600" />
              </div>
            )}
            <div>
              <p className="text-sm font-medium text-stone-700">
                {skipAi ? "Sans IA" : "Avec IA"}
              </p>
              <p className="text-xs text-stone-400">
                {skipAi
                  ? "Aucune analyse (ni description, ni visages) — s'applique aussi aux ZIP"
                  : "Chaque photo (y compris celles des ZIP) est analysée par l'IA en arrière-plan"
                }
              </p>
            </div>
          </div>
          <button
            onClick={onToggleSkipAi}
            disabled={isUploading}
            className={`relative w-12 h-6 rounded-full transition-colors duration-200 ${
              skipAi ? "bg-stone-300" : "bg-amber-500"
            } ${isUploading ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
            title={isUploading ? "Impossible de changer pendant un upload" : undefined}
          >
            <div
              className={`absolute top-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform duration-200 ${
                skipAi ? "left-0.5" : "left-[26px]"
              }`}
            />
          </button>
        </div>
      </div>

      {/* ZIP bulk upload (chunked, resumable) */}
      <div className="bg-white rounded-xl border border-stone-200 p-4 shadow-sm space-y-3">
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-lg bg-indigo-50 text-indigo-600 flex items-center justify-center flex-shrink-0">
            <Archive size={18} />
          </div>
          <div className="flex-1 min-w-0">
            <p className="text-sm font-medium text-stone-700">Importer un ou plusieurs ZIP</p>
            <p className="text-xs text-stone-400 mt-0.5">
              Fichiers de plusieurs Go acceptés — l'upload est découpé en morceaux et
              reprend automatiquement si la connexion saute (ou si vous rechargez la page).
            </p>
          </div>
        </div>

        <input
          ref={zipInputRef}
          type="file"
          multiple
          accept=".zip"
          className="hidden"
          onChange={(e) => e.target.files && handleZipSelected(e.target.files)}
        />
        <button
          onClick={() => zipInputRef.current?.click()}
          className="w-full flex items-center justify-center gap-2 px-4 py-2.5 bg-indigo-600 text-white rounded-lg text-sm font-medium hover:bg-indigo-700"
        >
          <Archive size={15} />
          Sélectionner des fichiers .zip
        </button>

        {zipJobs.length > 0 && (
          <div className="space-y-2 pt-1">
            {zipJobs.map((job) => {
              const pct = job.size > 0 ? Math.min(100, (job.sent / job.size) * 100) : 0;
              return (
                <div
                  key={job.name}
                  className="rounded-lg border border-stone-100 px-3 py-2 space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0 flex-1">
                      {job.status === "uploading" && <Loader2 size={13} className="animate-spin text-indigo-500 flex-shrink-0" />}
                      {job.status === "done" && <CheckCircle size={13} className="text-emerald-500 flex-shrink-0" />}
                      {job.status === "error" && <AlertCircle size={13} className="text-red-500 flex-shrink-0" />}
                      {job.status === "cancelled" && <AlertCircle size={13} className="text-stone-400 flex-shrink-0" />}
                      {job.status === "queued" && <Upload size={13} className="text-stone-300 flex-shrink-0" />}
                      <span className="text-xs text-stone-700 truncate">{job.name}</span>
                    </div>
                    <span className="text-[11px] text-stone-400 tabular-nums flex-shrink-0">
                      {formatBytes(job.sent)} / {formatBytes(job.size)}
                    </span>
                    {job.status === "uploading" && (
                      <button
                        onClick={() => cancelZipJob(job.name)}
                        className="text-stone-300 hover:text-red-500"
                        title="Annuler l'upload"
                      >
                        <XIcon size={13} />
                      </button>
                    )}
                  </div>
                  {(job.status === "uploading" || job.status === "queued") && (
                    <div className="w-full h-1.5 bg-stone-100 rounded-full overflow-hidden">
                      <div
                        className="h-full bg-indigo-500 rounded-full transition-all duration-300"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  )}
                  {job.status === "uploading" && job.rateBps > 0 && (
                    <p className="text-[10px] text-stone-400">
                      {Math.round(pct)}% · {formatBytes(job.rateBps)}/s ·
                      {Number.isFinite(job.etaSeconds) ? ` ${formatDuration(job.etaSeconds)} restant` : " calcul..."}
                    </p>
                  )}
                  {job.status === "error" && (
                    <p className="text-[11px] text-red-500">{job.error}</p>
                  )}
                  {job.status === "done" && (
                    <p className="text-[11px] text-emerald-600">Upload terminé — extraction côté serveur.</p>
                  )}
                  {job.status === "cancelled" && (
                    <p className="text-[11px] text-stone-400">Annulé</p>
                  )}
                </div>
              );
            })}
            {zipJobs.some((j) => j.status === "done" || j.status === "error" || j.status === "cancelled") && (
              <button
                onClick={clearFinishedZips}
                className="text-[11px] text-stone-400 hover:text-stone-600"
              >
                Effacer les uploads terminés
              </button>
            )}
          </div>
        )}

        {zipPending > 0 && (
          <p className="text-xs text-stone-400 flex items-center gap-1">
            <Loader2 size={11} className="animate-spin" />
            {zipPending} archive{zipPending > 1 ? "s" : ""} en cours d'extraction côté serveur
          </p>
        )}
      </div>

      {/* Analyze button for local-mode photos */}
      {skipAi && doneCount > 0 && !isUploading && (
        <button
          onClick={handleAnalyzePending}
          disabled={analyzing}
          className="w-full flex items-center justify-center gap-2 px-4 py-3 bg-gradient-to-r from-amber-500 to-orange-500 text-white rounded-xl text-sm font-semibold hover:from-amber-600 hover:to-orange-600 transition-all disabled:opacity-60 shadow-sm"
        >
          {analyzing ? (
            <Loader2 size={16} className="animate-spin" />
          ) : (
            <Sparkles size={16} />
          )}
          {analyzing
            ? "Lancement de l'analyse..."
            : "Lancer l'analyse IA sur les photos non analysées"
          }
        </button>
      )}
      {analyzeResult && (
        <p className="text-xs text-center text-stone-500">{analyzeResult}</p>
      )}

      {/* Drop zone */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={handleDrop}
        onClick={() => inputRef.current?.click()}
        className={`
          relative border-2 border-dashed rounded-2xl p-12 text-center cursor-pointer
          transition-all duration-200
          ${
            isDragging
              ? "border-vietnam-red bg-red-50 scale-[1.02]"
              : "border-stone-300 hover:border-vietnam-red/50 hover:bg-stone-50"
          }
        `}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          accept=".jpg,.jpeg,.png,.heic,.heif,.webp"
          className="hidden"
          onChange={(e) => e.target.files && onAddFiles(e.target.files)}
        />
        <div className="flex flex-col items-center gap-3">
          <div
            className={`p-4 rounded-full transition-colors ${
              isDragging ? "bg-vietnam-red/10" : "bg-stone-100"
            }`}
          >
            <ImagePlus
              size={32}
              className={isDragging ? "text-vietnam-red" : "text-stone-400"}
            />
          </div>
          <div>
            <p className="text-lg font-medium text-stone-700">
              Glissez vos photos ici
            </p>
            <p className="text-sm text-stone-400 mt-1">
              ou cliquez pour parcourir — JPG, PNG, HEIC (iPhone)
            </p>
          </div>
        </div>
      </div>

      {/* File list */}
      {files.length > 0 && (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-medium text-stone-500">
              {doneCount}/{totalCount}{" "}
              fichier{totalCount > 1 ? "s" : ""} envoyé{doneCount > 1 ? "s" : ""}
              {pendingCount > 0 && (
                <span className="text-stone-400 ml-1">
                  ({pendingCount} en attente)
                </span>
              )}
            </h3>
            {hasCompleted && (
              <button
                onClick={onClearCompleted}
                className="text-xs text-stone-400 hover:text-stone-600"
              >
                Effacer terminés
              </button>
            )}
          </div>

          {totalCount > 1 && (
            <div className="w-full h-2 bg-stone-100 rounded-full overflow-hidden">
              <div
                className="h-full bg-gradient-to-r from-vietnam-red to-red-500 rounded-full transition-all duration-500"
                style={{
                  width: `${totalCount > 0 ? (doneCount / totalCount) * 100 : 0}%`,
                }}
              />
            </div>
          )}

          <div className="space-y-1.5 max-h-64 overflow-y-auto">
            {files.map((f, i) => (
              <div
                key={i}
                className="flex items-center gap-3 bg-white rounded-lg px-3 py-2 border border-stone-100"
              >
                <div className="flex-shrink-0">
                  {f.status === "done" && (
                    <CheckCircle size={18} className="text-green-500" />
                  )}
                  {f.status === "error" && (
                    <AlertCircle size={18} className="text-red-500" />
                  )}
                  {f.status === "uploading" && (
                    <Loader2
                      size={18}
                      className="text-vietnam-red animate-spin"
                    />
                  )}
                  {f.status === "pending" && (
                    <Upload size={18} className="text-stone-300" />
                  )}
                </div>

                <div className="flex-1 min-w-0">
                  <p className="text-sm text-stone-700 truncate">
                    {f.file.name}
                  </p>
                  {f.status === "uploading" && (
                    <p className="text-xs text-amber-600">Envoi en cours...</p>
                  )}
                  {f.status === "done" && (
                    <p className="text-xs text-green-600">
                      {skipAi
                        ? "Enregistrée (mode local)"
                        : "Enregistrée — analyse IA en arrière-plan"
                      }
                    </p>
                  )}
                  {f.status === "error" && (
                    <p className="text-xs text-red-500">{f.error}</p>
                  )}
                </div>

                {f.status === "uploading" && (
                  <div className="w-20 h-1.5 bg-stone-100 rounded-full overflow-hidden">
                    <div
                      className="h-full bg-vietnam-red rounded-full transition-all duration-500"
                      style={{ width: `${f.progress}%` }}
                    />
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
