import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  X,
  Download,
  Loader2,
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  Image as ImageIcon,
  HardDrive,
  Sparkles,
  FolderTree,
} from "lucide-react";
import api from "../../api/client";
import { buildFolderTree } from "../../utils/folderTree";
import type {
  DownloadFormat,
  DownloadFormatStatus,
  TripDownloads,
  TripAccess,
  Folder,
} from "../../types";

const SKIP = { headers: { "x-mn-skip-auth-redirect": "1" } };

type Target = { kind: "trip" | "folder"; id: number; name: string; depth?: number };

function targetKey(t: Target): string {
  return `${t.kind}:${t.id}`;
}

function basePath(tripId: number, t: Target): string {
  return t.kind === "trip"
    ? `/api/trips/${tripId}/downloads`
    : `/api/trips/${tripId}/folders/${t.id}/downloads`;
}

function formatBytes(n: number | null): string {
  if (n == null) return "—";
  if (n < 1024) return `${n} o`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(0)} Ko`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} Mo`;
  return `${(n / 1024 ** 3).toFixed(2)} Go`;
}

function formatDate(s: string | null): string {
  if (!s) return "—";
  return new Date(s).toLocaleString("fr-FR", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function FormatCard({
  fmt,
  status,
  downloadUrl,
  isAdmin,
  onPrepare,
  preparing,
}: {
  fmt: DownloadFormat;
  status: DownloadFormatStatus | undefined;
  downloadUrl: string;
  isAdmin: boolean;
  onPrepare: (fmt: DownloadFormat) => void;
  preparing: boolean;
}) {
  const title = fmt === "web" ? "Format web (taille réduite)" : "Format original";
  const subtitle =
    fmt === "web"
      ? "Photos compressées (≈1920 px) — légères, idéales pour les écrans."
      : "Photos d'origine, meilleure qualité (impression) mais plus lourdes.";
  const Icon = fmt === "web" ? ImageIcon : HardDrive;

  const st = status?.status ?? "idle";
  const isBuilding = st === "building";
  const isReady = st === "ready" || (st === "stale" && !!status?.available);
  const isStale = st === "stale";
  const isError = st === "error" && !status?.available;

  return (
    <div className="border border-stone-200 rounded-xl p-4 space-y-3">
      <div className="flex items-start gap-3">
        <div
          className={`w-10 h-10 rounded-lg flex-shrink-0 flex items-center justify-center ${
            fmt === "web" ? "bg-amber-50 text-amber-600" : "bg-stone-100 text-stone-600"
          }`}
        >
          <Icon size={18} />
        </div>
        <div className="flex-1 min-w-0">
          <p className="font-medium text-stone-800 text-sm">{title}</p>
          <p className="text-xs text-stone-400 mt-0.5 leading-snug">{subtitle}</p>
        </div>
      </div>

      <div className="text-xs text-stone-500 space-y-1">
        {isBuilding && (
          <p className="flex items-center gap-1.5 text-amber-600">
            <Loader2 size={12} className="animate-spin" />
            Préparation en cours…
          </p>
        )}
        {isReady && (
          <>
            <p className="flex items-center gap-1.5 text-emerald-600">
              <CheckCircle2 size={12} /> Disponible
              {isStale && <span className="text-amber-500">(à régénérer)</span>}
            </p>
            <p>
              {status?.photo_count ?? "?"} photos · {formatBytes(status?.size ?? null)} · préparée le{" "}
              {formatDate(status?.built_at ?? null)}
            </p>
          </>
        )}
        {isError && (
          <p className="flex items-center gap-1.5 text-red-500">
            <AlertTriangle size={12} /> Échec lors de la dernière préparation
          </p>
        )}
        {st === "idle" && <p className="text-stone-400">Pas encore préparée.</p>}
      </div>

      <div className="flex gap-2">
        {isReady && (
          <a
            href={downloadUrl}
            className="flex-1 flex items-center justify-center gap-2 bg-vietnam-red text-white text-sm font-medium py-2 rounded-lg hover:bg-vietnam-red/90"
          >
            <Download size={14} /> Télécharger
          </a>
        )}
        {isAdmin && (
          <button
            onClick={() => onPrepare(fmt)}
            disabled={preparing || isBuilding}
            className="flex items-center justify-center gap-2 px-3 py-2 rounded-lg border border-stone-200 text-stone-600 hover:bg-stone-50 disabled:opacity-50 text-sm"
            title={isReady ? "Régénérer l'archive" : "Préparer l'archive"}
          >
            {preparing || isBuilding ? (
              <Loader2 size={14} className="animate-spin" />
            ) : isReady ? (
              <RefreshCw size={14} />
            ) : (
              <Sparkles size={14} />
            )}
            {isReady ? "Régénérer" : "Préparer"}
          </button>
        )}
        {!isAdmin && !isReady && !isBuilding && (
          <p className="flex-1 text-xs text-stone-400 italic py-2 text-center">
            Pas encore prête. Revenez plus tard ou demandez à l'organisateur.
          </p>
        )}
      </div>
    </div>
  );
}

export default function DownloadsPanel({
  tripId,
  tripName,
  isAdmin,
  isShare,
  shareToken,
  folders = [],
  onClose,
}: {
  tripId: number;
  tripName: string;
  isAdmin?: boolean;
  isShare?: boolean;
  shareToken?: string | null;
  folders?: Folder[];
  onClose: () => void;
}) {
  const [access, setAccess] = useState<TripAccess | null>(null);
  const [statuses, setStatuses] = useState<Record<string, TripDownloads>>({});
  const [error, setError] = useState<string | null>(null);
  const [preparing, setPreparing] = useState<string | null>(null); // `${key}:${fmt}`
  const [preparingAll, setPreparingAll] = useState(false);
  const pollRef = useRef<ReturnType<typeof setInterval>>();
  const skipOpt = isShare ? SKIP : undefined;

  // Which archives to show: owner sees event + every folder; a visitor sees the
  // event only with whole-event download rights, and only folders they can download.
  const targets = useMemo<Target[]>(() => {
    if (!access) return [];
    const list: Target[] = [];
    if (access.is_owner || access.download_all) {
      list.push({ kind: "trip", id: tripId, name: tripName });
    }
    // Natural alphanumeric tree order (parents before children).
    for (const f of buildFolderTree(folders)) {
      if (access.is_owner || access.download_folders.includes(f.id)) {
        list.push({ kind: "folder", id: f.id, name: f.name, depth: f.depth });
      }
    }
    return list;
  }, [access, folders, tripId, tripName]);

  // Non-overlapping roots of what may be downloaded: the event if whole-event
  // rights, else each top-level granted folder (archives are recursive, so a
  // granted parent already covers its subtree — no need to also grab children).
  const topLevelTargets = useMemo<Target[]>(() => {
    if (!access) return [];
    if (access.is_owner || access.download_all) return [{ kind: "trip", id: tripId, name: tripName }];
    const dl = new Set(access.download_folders);
    return folders
      .filter((f) => dl.has(f.id) && !(f.parent_id != null && dl.has(f.parent_id)))
      .map((f) => ({ kind: "folder", id: f.id, name: f.name }));
  }, [access, folders, tripId, tripName]);

  const readyCount = (fmt: DownloadFormat) =>
    topLevelTargets.filter((t) => {
      const st = statuses[targetKey(t)]?.[fmt];
      return !!st && (st.status === "ready" || (st.status === "stale" && st.available));
    }).length;

  // Trigger a browser download for each ready top-level archive (staggered so
  // browsers don't drop the subsequent ones).
  const downloadAll = (fmt: DownloadFormat) => {
    const ready = topLevelTargets.filter((t) => {
      const st = statuses[targetKey(t)]?.[fmt];
      return !!st && (st.status === "ready" || (st.status === "stale" && st.available));
    });
    ready.forEach((t, i) => {
      setTimeout(() => {
        const a = document.createElement("a");
        a.href = `${basePath(tripId, t)}/${fmt}`;
        a.download = "";
        document.body.appendChild(a);
        a.click();
        a.remove();
      }, i * 700);
    });
  };

  useEffect(() => {
    api
      .get<TripAccess>(`/api/trips/${tripId}/access`, skipOpt)
      .then(({ data }) => setAccess(data))
      .catch(() => setError("Impossible de récupérer vos droits."));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tripId]);

  const fetchStatuses = useCallback(async () => {
    if (targets.length === 0) return;
    try {
      const entries = await Promise.all(
        targets.map(async (t) => {
          const { data } = await api.get<TripDownloads>(basePath(tripId, t), skipOpt);
          return [targetKey(t), data] as const;
        }),
      );
      setStatuses(Object.fromEntries(entries));
      setError(null);
    } catch {
      setError("Impossible de récupérer l'état des archives.");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [targets, tripId]);

  useEffect(() => {
    fetchStatuses();
    pollRef.current = setInterval(fetchStatuses, 4000);
    return () => clearInterval(pollRef.current);
  }, [fetchStatuses]);

  const prepare = async (t: Target, fmt: DownloadFormat) => {
    if (!isAdmin) return;
    const key = `${targetKey(t)}:${fmt}`;
    setPreparing(key);
    setError(null);
    try {
      const { data } = await api.post<TripDownloads>(`${basePath(tripId, t)}/prepare`, { format: fmt });
      setStatuses((prev) => ({ ...prev, [targetKey(t)]: data }));
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || "Préparation impossible.");
    } finally {
      setPreparing(null);
    }
  };

  // Prepare every archive that isn't already built or building (event + all
  // folders × web/original). Empty folders are rejected server-side and ignored.
  const prepareAll = async () => {
    if (!isAdmin) return;
    setPreparingAll(true);
    setError(null);
    try {
      const jobs: Promise<unknown>[] = [];
      for (const t of targets) {
        const st = statuses[targetKey(t)];
        for (const fmt of ["web", "original"] as DownloadFormat[]) {
          const s = st?.[fmt]?.status;
          if (s === "ready" || s === "building") continue;
          jobs.push(
            api.post(`${basePath(tripId, t)}/prepare`, { format: fmt }).catch(() => {}),
          );
        }
      }
      await Promise.all(jobs);
      await fetchStatuses();
    } finally {
      setPreparingAll(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="w-full max-w-2xl bg-white rounded-2xl shadow-xl border border-stone-200 overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center justify-between px-6 py-4 border-b border-stone-100">
          <div className="flex items-center gap-2">
            <Download size={18} className="text-vietnam-red" />
            <h2 className="font-semibold text-stone-800">Télécharger — {tripName}</h2>
          </div>
          <button onClick={onClose} className="p-1 text-stone-400 hover:text-stone-600">
            <X size={20} />
          </button>
        </header>

        <div className="px-6 py-5 space-y-6 max-h-[70vh] overflow-y-auto">
          {error && (
            <p className="text-sm text-red-600 bg-red-50 border border-red-100 rounded-lg px-3 py-2">
              {error}
            </p>
          )}

          {access && topLevelTargets.length > 0 && (
            <div className="bg-amber-50 border border-amber-100 rounded-xl px-4 py-3 space-y-2">
              <p className="text-sm font-medium text-stone-700 flex items-center gap-1.5">
                <Download size={15} className="text-vietnam-red" /> Tout télécharger
              </p>
              <p className="text-xs text-stone-500">
                Récupère en une fois tout ce qui vous est autorisé
                {topLevelTargets.length > 1 ? ` (${topLevelTargets.length} archives)` : ""}.
              </p>
              <div className="flex flex-wrap gap-2">
                {(["web", "original"] as DownloadFormat[]).map((fmt) => {
                  const n = readyCount(fmt);
                  const tot = topLevelTargets.length;
                  return (
                    <button
                      key={fmt}
                      onClick={() => downloadAll(fmt)}
                      disabled={n === 0}
                      className="flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium bg-vietnam-red text-white hover:bg-vietnam-red/90 disabled:opacity-40"
                      title={n < tot ? `${n}/${tot} archive(s) prête(s)` : undefined}
                    >
                      <Download size={14} /> Tout en {fmt === "web" ? "web" : "original"}
                      <span className="font-normal opacity-80">{fmt === "web" ? " (taille réduite)" : " (plus long)"}</span>
                      {n > 0 && n < tot ? ` (${n}/${tot})` : ""}
                    </button>
                  );
                })}
              </div>
              {readyCount("web") === 0 && readyCount("original") === 0 && (
                <p className="text-[11px] text-amber-700">
                  Aucune archive prête pour l'instant — demandez à l'organisateur de les préparer.
                </p>
              )}
            </div>
          )}

          {isAdmin && access && targets.length > 0 && (
            <div className="flex items-center justify-between gap-3 bg-stone-50 border border-stone-200 rounded-xl px-4 py-3">
              <p className="text-xs text-stone-500">
                Prépare toutes les archives (évènement + tous les dossiers, web & original).
              </p>
              <button
                onClick={prepareAll}
                disabled={preparingAll}
                className="flex items-center gap-2 bg-vietnam-red text-white text-sm font-medium px-3 py-2 rounded-lg hover:bg-vietnam-red/90 disabled:opacity-50 flex-shrink-0"
              >
                {preparingAll ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
                Préparer tout
              </button>
            </div>
          )}

          {!access ? (
            <div className="flex items-center gap-2 text-sm text-stone-400 py-6 justify-center">
              <Loader2 size={16} className="animate-spin" /> Chargement…
            </div>
          ) : targets.length === 0 ? (
            <p className="text-sm text-stone-400 text-center py-6">
              Aucun téléchargement disponible pour vous.
            </p>
          ) : (
            targets.map((t) => {
              const dl = statuses[targetKey(t)];
              const bp = basePath(tripId, t);
              return (
                <section key={targetKey(t)} className="space-y-3" style={{ marginLeft: (t.depth ?? 0) * 14 }}>
                  <h3 className="text-sm font-semibold text-stone-700 flex items-center gap-1.5">
                    {t.kind === "trip" ? <Download size={14} /> : <FolderTree size={14} />}
                    {t.kind === "trip" ? "Évènement entier" : `Dossier — ${t.name}`}
                  </h3>
                  <FormatCard
                    fmt="web"
                    status={dl?.web}
                    downloadUrl={`${bp}/web`}
                    isAdmin={!!isAdmin}
                    onPrepare={(fmt) => prepare(t, fmt)}
                    preparing={preparing === `${targetKey(t)}:web`}
                  />
                  <FormatCard
                    fmt="original"
                    status={dl?.original}
                    downloadUrl={`${bp}/original`}
                    isAdmin={!!isAdmin}
                    onPrepare={(fmt) => prepare(t, fmt)}
                    preparing={preparing === `${targetKey(t)}:original`}
                  />
                </section>
              );
            })
          )}

          {isAdmin && targets.length > 0 && (
            <p className="text-xs text-stone-400 leading-relaxed">
              Une fois préparée, une archive reste disponible jusqu'à ce que les photos
              changent — elle apparaît alors « à régénérer ».
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
