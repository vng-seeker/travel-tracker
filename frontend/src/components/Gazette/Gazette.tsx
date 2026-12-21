import { useState, useEffect, useCallback } from "react";
import {
  ArrowLeft,
  Loader2,
  Wand2,
  Sparkles,
  Download,
  Send,
  RefreshCw,
  Users,
  UserCheck,
  CheckSquare,
  Square,
  Check,
  FileText,
  Archive,
} from "lucide-react";
import api from "../../api/client";
import type {
  FamileoEdition,
  FamileoMoment,
  FamileoPhoto,
  GazetteFace,
  GazetteEditionSummary,
} from "../../types";

interface GazetteProps {
  onBack: () => void;
}

function dateInputValue(iso: string | null): string {
  if (!iso) return "";
  return iso.slice(0, 10); // YYYY-MM-DD
}

export default function Gazette({ onBack }: GazetteProps) {
  const [edition, setEdition] = useState<FamileoEdition | null>(null);
  const [loading, setLoading] = useState(true);
  const [preparing, setPreparing] = useState(false);
  const [captioning, setCaptioning] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [publishMsg, setPublishMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [familyNote, setFamilyNote] = useState("");
  const [faces, setFaces] = useState<GazetteFace[]>([]);
  const [pdfBusy, setPdfBusy] = useState<string | null>(null);
  const [archives, setArchives] = useState<GazetteEditionSummary[]>([]);
  const [openClosing, setOpenClosing] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get<FamileoEdition>("/api/famileo/editions/current");
      setEdition(data);
      setError(null);
    } catch {
      setError("Impossible de charger la gazette.");
    } finally {
      setLoading(false);
    }
  }, []);

  const loadNote = useCallback(async () => {
    try {
      const { data } = await api.get<{ family_note: string }>("/api/famileo/family-note");
      setFamilyNote(data.family_note ?? "");
    } catch {
      /* non bloquant */
    }
  }, []);

  const loadFaces = useCallback(async () => {
    try {
      const { data } = await api.get<GazetteFace[]>("/api/famileo/faces");
      setFaces(data);
    } catch {
      /* non bloquant */
    }
  }, []);

  const loadArchives = useCallback(async () => {
    try {
      const { data } = await api.get<GazetteEditionSummary[]>("/api/famileo/editions");
      setArchives(data);
    } catch {
      /* non bloquant */
    }
  }, []);

  useEffect(() => {
    load();
    loadNote();
    loadFaces();
    loadArchives();
  }, [load, loadNote, loadFaces, loadArchives]);

  const saveNote = async (note: string) => {
    try {
      await api.put("/api/famileo/family-note", { family_note: note });
    } catch {
      setError("Encart famille non enregistré.");
    }
  };

  const nameFace = async (faceId: number, name: string) => {
    const trimmed = name.trim();
    if (!trimmed) return;
    try {
      await api.post(`/api/famileo/faces/${faceId}/name`, { name: trimmed });
      await loadFaces();
    } catch {
      setError("Impossible d'enregistrer cette personne.");
    }
  };

  const prepare = async () => {
    setPreparing(true);
    setError(null);
    try {
      const { data } = await api.post<FamileoEdition>("/api/famileo/editions/current/prepare");
      setEdition(data);
      loadFaces();
    } catch {
      setError("La préparation a échoué.");
    } finally {
      setPreparing(false);
    }
  };

  const generateCaptions = async (force: boolean) => {
    setCaptioning(true);
    setError(null);
    try {
      const { data } = await api.post<FamileoEdition>(
        `/api/famileo/editions/current/captions?force=${force}`
      );
      setEdition(data);
    } catch {
      setError("La génération des légendes a échoué.");
    } finally {
      setCaptioning(false);
    }
  };

  const doExport = async () => {
    setExporting(true);
    setError(null);
    try {
      const resp = await api.get("/api/famileo/editions/current/export", {
        responseType: "blob",
      });
      const url = window.URL.createObjectURL(resp.data as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `gazette-${edition?.closing_date ?? "export"}.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
      await load(); // status becomes "exported"
    } catch {
      setError("Rien à exporter, ou export impossible.");
    } finally {
      setExporting(false);
    }
  };

  const doPdf = async (closing?: string) => {
    const key = closing ?? "current";
    setPdfBusy(key);
    setError(null);
    try {
      const path = closing
        ? `/api/famileo/editions/${closing}/pdf`
        : `/api/famileo/editions/current/pdf`;
      const resp = await api.get(path, { responseType: "blob" });
      const url = window.URL.createObjectURL(resp.data as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `gazette-${closing ?? edition?.closing_date ?? "souvenir"}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch {
      setError("PDF indisponible (aucune photo « à publier » ?).");
    } finally {
      setPdfBusy(null);
    }
  };

  const doPublish = async (limit?: number) => {
    const n = edition?.included_count ?? 0;
    const label = limit ? `un essai à ${limit} photo` : `${n} photo(s)`;
    if (!window.confirm(`Publier ${label} sur Famileo ?`)) return;
    setPublishing(true);
    setError(null);
    setPublishMsg(null);
    try {
      const { data } = await api.post<{
        published: number;
        skipped: number;
        failed: { id: number; error: string }[];
        quota_reached: boolean;
      }>(`/api/famileo/editions/current/publish${limit ? `?limit=${limit}` : ""}`);
      const parts = [`${data.published} publiée(s)`];
      if (data.skipped) parts.push(`${data.skipped} déjà publiée(s)`);
      if (data.failed.length) parts.push(`${data.failed.length} en échec`);
      if (data.quota_reached) parts.push("quota Famileo atteint");
      setPublishMsg(parts.join(" · "));
      await load();
    } catch (e: any) {
      setError(e?.response?.data?.detail ?? "Publication sur Famileo impossible.");
    } finally {
      setPublishing(false);
    }
  };

  // ── Local, optimistic photo edits ──────────────────────────
  const patchPhoto = async (photoId: number, patch: Partial<Pick<FamileoPhoto, "caption" | "include">> & { taken_at?: string | null }) => {
    setEdition((prev) => prev && applyPhotoPatch(prev, photoId, patch));
    try {
      await api.patch(`/api/famileo/photos/${photoId}`, patch);
    } catch {
      setError("Modification non enregistrée.");
      load();
    }
  };

  const [regenMoment, setRegenMoment] = useState<number | null>(null);
  const saveMomentContext = async (momentId: number, context: string, regenerate: boolean) => {
    if (regenerate) setRegenMoment(momentId);
    try {
      const { data } = await api.patch<FamileoMoment>(`/api/famileo/moments/${momentId}`, {
        context,
        regenerate,
      });
      setEdition((prev) => prev && replaceMoment(prev, data));
    } catch {
      setError("Contexte non enregistré.");
    } finally {
      setRegenMoment(null);
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center text-stone-400">
        <Loader2 className="animate-spin" />
      </div>
    );
  }

  if (openClosing) {
    return (
      <ArchiveEditor
        closing={openClosing}
        onClose={() => {
          setOpenClosing(null);
          loadArchives();
        }}
      />
    );
  }

  const notConfigured = !edition || edition.closing_date === null;

  return (
    <div className="min-h-screen bg-stone-50 pb-24">
      {/* Header */}
      <header className="sticky top-0 z-20 bg-white border-b border-stone-200 px-4 py-3 flex items-center gap-3">
        <button onClick={onBack} className="text-stone-500 hover:text-stone-800" title="Retour">
          <ArrowLeft size={20} />
        </button>
        <div className="flex-1 min-w-0">
          <h1 className="font-semibold text-stone-800 leading-tight">Gazette Famileo</h1>
          {edition?.closing_label && (
            <p className="text-xs text-stone-500 truncate">{edition.closing_label}</p>
          )}
        </div>
        {edition?.status && (
          <span className="text-xs px-2 py-0.5 rounded-full bg-stone-100 text-stone-600 border border-stone-200">
            {edition.status}
          </span>
        )}
      </header>

      {error && (
        <div className="mx-4 mt-3 px-3 py-2 rounded-lg bg-red-50 border border-red-200 text-red-700 text-sm">
          {error}
        </div>
      )}

      {notConfigured ? (
        <div className="p-6 text-center text-stone-500">
          Le cycle Famileo n'est pas configuré (FAMILEO_REFERENCE_CLOSING).
        </div>
      ) : (
        <>
          {/* Summary + actions */}
          <div className="p-4">
            <div className="bg-white rounded-xl border border-stone-200 p-4">
              <p className="text-sm text-stone-600">
                <strong>{edition!.photos_in_period}</strong> photo(s) sur la période ·{" "}
                <strong>{edition!.included_count}</strong> à publier · objectif{" "}
                {edition!.target_min}–{edition!.target_max}
              </p>
              <div className="mt-3 flex flex-wrap gap-2">
                <button
                  onClick={prepare}
                  disabled={preparing}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-stone-800 text-white text-sm disabled:opacity-50"
                >
                  {preparing ? <Loader2 size={15} className="animate-spin" /> : <Wand2 size={15} />}
                  {edition!.prepared ? "Reconstruire" : "Préparer la gazette"}
                </button>
                <button
                  onClick={() => generateCaptions(false)}
                  disabled={captioning || !edition!.prepared}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-stone-300 text-stone-700 text-sm disabled:opacity-50"
                >
                  {captioning ? <Loader2 size={15} className="animate-spin" /> : <Sparkles size={15} />}
                  Générer les légendes
                </button>
                <button
                  onClick={doExport}
                  disabled={exporting || edition!.included_count === 0}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-stone-300 text-stone-700 text-sm disabled:opacity-50"
                >
                  {exporting ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />}
                  Exporter
                </button>
                <button
                  onClick={() => doPdf()}
                  disabled={pdfBusy !== null || edition!.included_count === 0}
                  title="Télécharger un beau PDF souvenir (pour la famille hors Famileo)"
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-stone-300 text-stone-700 text-sm disabled:opacity-50"
                >
                  {pdfBusy === "current" ? <Loader2 size={15} className="animate-spin" /> : <FileText size={15} />}
                  PDF
                </button>
                <button
                  onClick={() => doPublish()}
                  disabled={publishing || edition!.included_count === 0}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-emerald-600 text-white text-sm disabled:opacity-50"
                >
                  {publishing ? <Loader2 size={15} className="animate-spin" /> : <Send size={15} />}
                  Publier sur Famileo
                </button>
                <button
                  onClick={() => doPublish(1)}
                  disabled={publishing || edition!.included_count === 0}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-emerald-300 text-emerald-700 text-sm disabled:opacity-50"
                >
                  Essai (1 photo)
                </button>
              </div>
              {publishMsg && (
                <p className="mt-3 text-sm text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2">
                  {publishMsg}
                </p>
              )}
            </div>
          </div>

          {/* Encart famille + visages */}
          <div className="px-4 pb-1 space-y-4">
            <FamilyNoteCard note={familyNote} onChange={setFamilyNote} onSave={saveNote} />
            <FacesPanel faces={faces} onName={nameFace} onRefresh={loadFaces} />
          </div>

          {/* Moments */}
          {!edition!.prepared && (
            <p className="px-4 text-sm text-stone-500">
              Lance « Préparer la gazette » pour obtenir une sélection automatique.
            </p>
          )}

          <div className="px-4 space-y-5">
            {edition!.moments.map((m) => (
              <MomentCard
                key={m.id}
                moment={m}
                regenerating={regenMoment === m.id}
                onSaveContext={saveMomentContext}
                onPatchPhoto={patchPhoto}
              />
            ))}
          </div>

          <ArchivesPanel
            archives={archives.filter((a) => a.closing_date !== edition!.closing_date)}
            pdfBusy={pdfBusy}
            onPdf={doPdf}
            onOpen={setOpenClosing}
          />
        </>
      )}
    </div>
  );
}

// ── Archive editor (ouvrir une édition passée) ───────────────
// Nommer les personnes puis régénérer les légendes d'une gazette archivée.
// Réutilise FacesPanel + MomentCard ; les PATCH photo/moment et le nommage de
// visage sont déjà indépendants de l'édition courante (par id).

function ArchiveEditor({ closing, onClose }: { closing: string; onClose: () => void }) {
  const [edition, setEdition] = useState<FamileoEdition | null>(null);
  const [faces, setFaces] = useState<GazetteFace[]>([]);
  const [loading, setLoading] = useState(true);
  const [detecting, setDetecting] = useState(false);
  const [captioning, setCaptioning] = useState(false);
  const [pdfBusy, setPdfBusy] = useState(false);
  const [regenMoment, setRegenMoment] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadEdition = useCallback(async () => {
    try {
      const { data } = await api.get<FamileoEdition>(`/api/famileo/editions/${closing}`);
      setEdition(data);
    } catch {
      setError("Impossible de charger cette gazette.");
    } finally {
      setLoading(false);
    }
  }, [closing]);

  const loadFaces = useCallback(async () => {
    try {
      const { data } = await api.get<GazetteFace[]>(`/api/famileo/editions/${closing}/faces`);
      setFaces(data);
    } catch {
      /* non bloquant */
    }
  }, [closing]);

  useEffect(() => {
    loadEdition();
    loadFaces();
  }, [loadEdition, loadFaces]);

  const detectFaces = async () => {
    setDetecting(true);
    setError(null);
    try {
      const { data } = await api.post<GazetteFace[]>(`/api/famileo/editions/${closing}/faces/detect`);
      setFaces(data);
    } catch {
      setError("La reconnaissance des visages a échoué.");
    } finally {
      setDetecting(false);
    }
  };

  const nameFace = async (faceId: number, name: string) => {
    const trimmed = name.trim();
    if (!trimmed) return;
    try {
      await api.post(`/api/famileo/faces/${faceId}/name`, { name: trimmed });
      await loadFaces();
    } catch {
      setError("Impossible d'enregistrer cette personne.");
    }
  };

  const regenCaptions = async () => {
    setCaptioning(true);
    setError(null);
    try {
      const { data } = await api.post<FamileoEdition>(
        `/api/famileo/editions/${closing}/captions?force=true`
      );
      setEdition(data);
    } catch {
      setError("La génération des légendes a échoué.");
    } finally {
      setCaptioning(false);
    }
  };

  const patchPhoto = async (
    photoId: number,
    patch: { caption?: string; include?: boolean; taken_at?: string | null }
  ) => {
    setEdition((prev) => prev && applyPhotoPatch(prev, photoId, patch));
    try {
      await api.patch(`/api/famileo/photos/${photoId}`, patch);
    } catch {
      setError("Modification non enregistrée.");
      loadEdition();
    }
  };

  const saveMomentContext = async (momentId: number, context: string, regenerate: boolean) => {
    if (regenerate) setRegenMoment(momentId);
    try {
      const { data } = await api.patch<FamileoMoment>(`/api/famileo/moments/${momentId}`, {
        context,
        regenerate,
      });
      setEdition((prev) => prev && replaceMoment(prev, data));
    } catch {
      setError("Contexte non enregistré.");
    } finally {
      setRegenMoment(null);
    }
  };

  const doPdf = async () => {
    setPdfBusy(true);
    setError(null);
    try {
      const resp = await api.get(`/api/famileo/editions/${closing}/pdf`, { responseType: "blob" });
      const url = window.URL.createObjectURL(resp.data as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `gazette-${closing}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch {
      setError("PDF indisponible (aucune photo « à publier » ?).");
    } finally {
      setPdfBusy(false);
    }
  };

  const toConfirm = faces.filter((f) => !f.confirmed).length;

  return (
    <div className="min-h-screen bg-stone-50 pb-24">
      <header className="sticky top-0 z-20 bg-white border-b border-stone-200 px-4 py-3 flex items-center gap-3">
        <button onClick={onClose} className="text-stone-500 hover:text-stone-800" title="Retour à la gazette">
          <ArrowLeft size={20} />
        </button>
        <div className="flex-1 min-w-0">
          <h1 className="font-semibold text-stone-800 leading-tight">Édition archivée</h1>
          {edition?.closing_label && (
            <p className="text-xs text-stone-500 truncate">{edition.closing_label}</p>
          )}
        </div>
        {edition?.status && (
          <span className="text-xs px-2 py-0.5 rounded-full bg-stone-100 text-stone-600 border border-stone-200">
            {edition.status}
          </span>
        )}
      </header>

      {error && (
        <div className="mx-4 mt-3 px-3 py-2 rounded-lg bg-red-50 border border-red-200 text-red-700 text-sm">
          {error}
        </div>
      )}

      {loading ? (
        <div className="min-h-[40vh] flex items-center justify-center text-stone-400">
          <Loader2 className="animate-spin" />
        </div>
      ) : !edition ? null : (
        <>
          <div className="p-4">
            <div className="bg-white rounded-xl border border-stone-200 p-4">
              <p className="text-sm text-stone-600">
                <strong>{edition.included_count}</strong> photo(s) à publier ·{" "}
                <strong>{toConfirm}</strong> visage(s) à confirmer
              </p>
              <div className="mt-3 flex flex-wrap gap-2">
                <button
                  onClick={detectFaces}
                  disabled={detecting}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-stone-800 text-white text-sm disabled:opacity-50"
                >
                  {detecting ? <Loader2 size={15} className="animate-spin" /> : <UserCheck size={15} />}
                  Reconnaître les visages
                </button>
                <button
                  onClick={regenCaptions}
                  disabled={captioning}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-stone-300 text-stone-700 text-sm disabled:opacity-50"
                >
                  {captioning ? <Loader2 size={15} className="animate-spin" /> : <Sparkles size={15} />}
                  Régénérer les légendes
                </button>
                <button
                  onClick={doPdf}
                  disabled={pdfBusy || edition.included_count === 0}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-stone-300 text-stone-700 text-sm disabled:opacity-50"
                >
                  {pdfBusy ? <Loader2 size={15} className="animate-spin" /> : <FileText size={15} />}
                  PDF
                </button>
              </div>
              <p className="mt-3 text-xs text-stone-400">
                Reconnais les visages, confirme qui est qui ci-dessous, puis régénère les légendes :
                les prénoms confirmés apparaîtront dedans.
              </p>
            </div>
          </div>

          <div className="px-4 pb-1">
            <FacesPanel faces={faces} onName={nameFace} onRefresh={loadFaces} />
          </div>

          <div className="px-4 space-y-5">
            {edition.moments.map((m) => (
              <MomentCard
                key={m.id}
                moment={m}
                regenerating={regenMoment === m.id}
                onSaveContext={saveMomentContext}
                onPatchPhoto={patchPhoto}
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}

// ── Archives (éditions passées) ──────────────────────────────

interface ArchivesPanelProps {
  archives: GazetteEditionSummary[];
  pdfBusy: string | null;
  onPdf: (closing: string) => void;
  onOpen: (closing: string) => void;
}

function ArchivesPanel({ archives, pdfBusy, onPdf, onOpen }: ArchivesPanelProps) {
  if (archives.length === 0) return null;
  return (
    <div className="px-4 pt-6 pb-2">
      <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-700 mb-3">
        <Archive size={16} /> Archives
      </h3>
      <div className="space-y-2">
        {archives.map((a) => (
          <div
            key={a.closing_date}
            className="flex items-center gap-3 bg-white rounded-xl border border-stone-200 p-2.5"
          >
            {a.cover_photo_id ? (
              <img
                src={`/api/famileo/photos/${a.cover_photo_id}/thumb`}
                alt=""
                className="w-14 h-14 rounded-lg object-cover flex-shrink-0"
              />
            ) : (
              <div className="w-14 h-14 rounded-lg bg-stone-100 flex items-center justify-center flex-shrink-0">
                <Archive size={18} className="text-stone-300" />
              </div>
            )}
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium text-stone-700 truncate">{a.closing_label}</p>
              <p className="text-xs text-stone-400">
                {a.included_count} photo(s) publiée(s) · {a.photo_count} au total
              </p>
            </div>
            <button
              onClick={() => onOpen(a.closing_date)}
              title="Ouvrir : nommer les personnes, régénérer les légendes"
              className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-stone-300 text-stone-700 text-sm flex-shrink-0"
            >
              <UserCheck size={15} />
              Ouvrir
            </button>
            <button
              onClick={() => onPdf(a.closing_date)}
              disabled={pdfBusy !== null || a.included_count === 0}
              title="Télécharger le PDF souvenir de cette gazette"
              className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white border border-stone-300 text-stone-700 text-sm disabled:opacity-50 flex-shrink-0"
            >
              {pdfBusy === a.closing_date ? (
                <Loader2 size={15} className="animate-spin" />
              ) : (
                <FileText size={15} />
              )}
              PDF
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

// ── Moment card ──────────────────────────────────────────────

interface MomentCardProps {
  moment: FamileoMoment;
  regenerating: boolean;
  onSaveContext: (momentId: number, context: string, regenerate: boolean) => void;
  onPatchPhoto: (photoId: number, patch: { caption?: string; include?: boolean; taken_at?: string | null }) => void;
}

function MomentCard({ moment, regenerating, onSaveContext, onPatchPhoto }: MomentCardProps) {
  const [context, setContext] = useState(moment.context ?? "");

  return (
    <section className="bg-white rounded-xl border border-stone-200 overflow-hidden">
      <div className="px-4 py-3 border-b border-stone-100">
        <p className="text-sm font-medium text-stone-700">
          {moment.city || "Lieu inconnu"}
          {moment.started_at && (
            <span className="text-stone-400 font-normal"> · {dateInputValue(moment.started_at)}</span>
          )}
        </p>
        <div className="mt-2 flex items-center gap-2">
          <input
            value={context}
            onChange={(e) => setContext(e.target.value)}
            onBlur={() => context !== (moment.context ?? "") && onSaveContext(moment.id, context, false)}
            placeholder="Contexte (ex. anniversaire de mamie)"
            className="flex-1 text-sm px-2 py-1.5 rounded-lg border border-stone-200 focus:border-stone-400 outline-none"
          />
          <button
            onClick={() => onSaveContext(moment.id, context, true)}
            disabled={regenerating}
            title="Régénérer les légendes de ce moment"
            className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-stone-100 text-stone-600 text-xs disabled:opacity-50"
          >
            {regenerating ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
            Régénérer
          </button>
        </div>
      </div>

      <div className="divide-y divide-stone-100">
        {moment.photos.map((p) => (
          <PhotoRow key={p.id} photo={p} onPatch={onPatchPhoto} />
        ))}
      </div>
    </section>
  );
}

// ── Photo row ────────────────────────────────────────────────

interface PhotoRowProps {
  photo: FamileoPhoto;
  onPatch: (photoId: number, patch: { caption?: string; include?: boolean; taken_at?: string | null }) => void;
}

function PhotoRow({ photo, onPatch }: PhotoRowProps) {
  const [caption, setCaption] = useState(photo.caption ?? "");

  // Keep local caption in sync when a regeneration replaces it upstream.
  useEffect(() => {
    setCaption(photo.caption ?? "");
  }, [photo.caption]);

  return (
    <div className="p-3 flex gap-3">
      <img
        src={photo.thumb_url}
        alt=""
        className="w-24 h-24 object-cover rounded-lg flex-shrink-0 bg-stone-100"
        loading="lazy"
      />
      <div className="flex-1 min-w-0 space-y-2">
        <div className="flex items-center gap-3 flex-wrap">
          <input
            type="date"
            value={dateInputValue(photo.taken_at)}
            onChange={(e) =>
              onPatch(photo.id, { taken_at: e.target.value ? `${e.target.value}T12:00:00` : null })
            }
            className="text-xs px-2 py-1 rounded border border-stone-200"
          />
          {photo.face_count > 0 && (
            <span className="flex items-center gap-1 text-xs text-stone-400">
              <Users size={12} /> {photo.face_count}
            </span>
          )}
          <button
            onClick={() => onPatch(photo.id, { include: !photo.include })}
            className={`ml-auto flex items-center gap-1.5 text-sm ${
              photo.include ? "text-emerald-600" : "text-stone-400"
            }`}
          >
            {photo.include ? <CheckSquare size={16} /> : <Square size={16} />}
            À publier
          </button>
        </div>
        <textarea
          value={caption}
          onChange={(e) => setCaption(e.target.value)}
          onBlur={() => caption !== (photo.caption ?? "") && onPatch(photo.id, { caption })}
          rows={3}
          placeholder="Légende…"
          className="w-full text-sm px-2 py-1.5 rounded-lg border border-stone-200 focus:border-stone-400 outline-none resize-y"
        />
      </div>
    </div>
  );
}

// ── Family note card ─────────────────────────────────────────

interface FamilyNoteCardProps {
  note: string;
  onChange: (v: string) => void;
  onSave: (v: string) => void;
}

function FamilyNoteCard({ note, onChange, onSave }: FamilyNoteCardProps) {
  return (
    <section className="bg-white rounded-xl border border-stone-200 p-4">
      <p className="text-sm font-medium text-stone-700">Profil de la famille</p>
      <p className="text-xs text-stone-400 mt-0.5">
        Contexte durable réutilisé à chaque gazette (prénoms, animaux, habitudes…). L'IA s'appuie
        dessus pour les légendes.
      </p>
      <textarea
        value={note}
        onChange={(e) => onChange(e.target.value)}
        onBlur={() => onSave(note)}
        rows={3}
        placeholder="Ex. Linh est notre fille, mariée à Marc. Les chats s'appellent Noctis et Luna."
        className="mt-2 w-full text-sm px-2 py-1.5 rounded-lg border border-stone-200 focus:border-stone-400 outline-none resize-y"
      />
    </section>
  );
}

// ── Faces panel (confirm who is who) ─────────────────────────

interface FacesPanelProps {
  faces: GazetteFace[];
  onName: (faceId: number, name: string) => void;
  onRefresh: () => void;
}

function FacesPanel({ faces, onName, onRefresh }: FacesPanelProps) {
  if (faces.length === 0) return null;
  const confirmed = faces.filter((f) => f.confirmed);
  const toConfirm = faces.filter((f) => !f.confirmed);

  return (
    <section className="bg-white rounded-xl border border-stone-200 p-4">
      <div className="flex items-center gap-2">
        <UserCheck size={16} className="text-stone-500" />
        <p className="text-sm font-medium text-stone-700 flex-1">
          Personnes sur ces photos
          <span className="text-stone-400 font-normal"> · {toConfirm.length} à confirmer</span>
        </p>
        <button onClick={onRefresh} title="Rafraîchir" className="text-stone-400 hover:text-stone-600">
          <RefreshCw size={14} />
        </button>
      </div>
      <p className="text-xs text-stone-400 mt-0.5">
        Seules les personnes <strong>confirmées</strong> sont nommées dans les légendes.
      </p>

      {toConfirm.length > 0 && (
        <div className="mt-3 grid grid-cols-2 sm:grid-cols-3 gap-3">
          {toConfirm.map((f) => (
            <FaceConfirmCard key={f.face_id} face={f} onName={onName} />
          ))}
        </div>
      )}

      {confirmed.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {confirmed.map((f) => (
            <span
              key={f.face_id}
              className="flex items-center gap-1 text-xs px-2 py-1 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-700"
            >
              <Check size={11} /> {f.person_name}
            </span>
          ))}
        </div>
      )}
    </section>
  );
}

function FaceConfirmCard({ face, onName }: { face: GazetteFace; onName: (id: number, name: string) => void }) {
  const [name, setName] = useState(face.person_name ?? "");

  return (
    <div className="flex flex-col items-center gap-1.5 text-center">
      {face.crop_path ? (
        <img
          src={`/face_crops/${face.crop_path}`}
          alt=""
          className="w-16 h-16 object-cover rounded-lg bg-stone-100"
          loading="lazy"
        />
      ) : (
        <div className="w-16 h-16 rounded-lg bg-stone-100 flex items-center justify-center text-stone-300">
          <Users size={20} />
        </div>
      )}
      <div className="flex w-full items-center gap-1">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && onName(face.face_id, name)}
          placeholder={face.person_name ? `${face.person_name} ?` : "Prénom…"}
          className="flex-1 min-w-0 text-xs px-1.5 py-1 rounded border border-stone-200 focus:border-stone-400 outline-none"
        />
        <button
          onClick={() => onName(face.face_id, name)}
          disabled={!name.trim()}
          title="Confirmer"
          className="flex-shrink-0 p-1 rounded bg-emerald-600 text-white disabled:opacity-40"
        >
          <Check size={13} />
        </button>
      </div>
    </div>
  );
}

// ── Immutable update helpers ─────────────────────────────────

function applyPhotoPatch(
  ed: FamileoEdition,
  photoId: number,
  patch: Partial<FamileoPhoto>
): FamileoEdition {
  let included = ed.included_count;
  const moments = ed.moments.map((m) => ({
    ...m,
    photos: m.photos.map((p) => {
      if (p.id !== photoId) return p;
      if (patch.include !== undefined && patch.include !== p.include) {
        included += patch.include ? 1 : -1;
      }
      return { ...p, ...patch };
    }),
  }));
  return { ...ed, moments, included_count: included };
}

function replaceMoment(ed: FamileoEdition, moment: FamileoMoment): FamileoEdition {
  return { ...ed, moments: ed.moments.map((m) => (m.id === moment.id ? moment : m)) };
}
