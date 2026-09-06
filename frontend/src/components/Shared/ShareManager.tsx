import { useCallback, useEffect, useState } from "react";
import { X, Link2, Copy, Check, Trash2, Loader2, Plus, Download, Eye } from "lucide-react";
import api from "../../api/client";
import type { Share, Folder } from "../../types";
import { buildFolderTree } from "../../utils/folderTree";

function shareUrl(token: string): string {
  return `${window.location.origin}/s/${token}`;
}

export default function ShareManager({
  tripId,
  tripName,
  folders,
  onClose,
}: {
  tripId: number;
  tripName: string;
  folders: Folder[];
  onClose: () => void;
}) {
  const [shares, setShares] = useState<Share[]>([]);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [copied, setCopied] = useState<number | null>(null);

  // New-link form
  const [label, setLabel] = useState("");
  const [password, setPassword] = useState("");
  const [expiresInDays, setExpiresInDays] = useState("");
  const [scopeAll, setScopeAll] = useState(true);
  const [selectedFolderIds, setSelectedFolderIds] = useState<Set<number>>(new Set());
  const [canDownload, setCanDownload] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const { data } = await api.get<Share[]>(`/api/trips/${tripId}/shares`);
      setShares(data);
    } catch {
      // interceptor handles 401
    } finally {
      setLoading(false);
    }
  }, [tripId]);

  useEffect(() => {
    load();
  }, [load]);

  const toggleFolder = (id: number) => {
    setSelectedFolderIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!scopeAll && selectedFolderIds.size === 0) return;
    setCreating(true);
    try {
      await api.post(`/api/trips/${tripId}/shares`, {
        label: label.trim() || null,
        password: password || null,
        expires_in_days: expiresInDays ? parseInt(expiresInDays, 10) : null,
        can_download: canDownload,
        folder_ids: scopeAll ? null : [...selectedFolderIds],
      });
      setLabel("");
      setPassword("");
      setExpiresInDays("");
      setScopeAll(true);
      setSelectedFolderIds(new Set());
      setCanDownload(false);
      await load();
    } finally {
      setCreating(false);
    }
  };

  const revoke = async (id: number) => {
    if (!confirm("Révoquer ce lien ? L'accès sera immédiatement coupé.")) return;
    await api.delete(`/api/shares/${id}`);
    await load();
  };

  const copy = async (share: Share) => {
    await navigator.clipboard.writeText(shareUrl(share.token));
    setCopied(share.id);
    setTimeout(() => setCopied(null), 1500);
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="w-full max-w-lg bg-white rounded-2xl shadow-xl max-h-[85vh] overflow-y-auto"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-6 py-4 border-b border-stone-100 sticky top-0 bg-white">
          <div className="flex items-center gap-2">
            <Link2 size={18} className="text-vietnam-red" />
            <h2 className="font-bold text-stone-800">Partager « {tripName} »</h2>
          </div>
          <button onClick={onClose} className="text-stone-400 hover:text-stone-600">
            <X size={20} />
          </button>
        </div>

        <div className="p-6 space-y-6">
          <p className="text-sm text-stone-500">
            Crée un lien secret. Toute personne ayant le lien (et le mot de passe, s'il y en a un)
            pourra voir le contenu autorisé, sans compte. Choisissez la portée (tout l'évènement ou
            certains dossiers) et si le téléchargement est permis. Les visages et la gestion restent privés.
          </p>

          {/* Create form */}
          <form onSubmit={create} className="space-y-3 bg-stone-50 rounded-xl p-4">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="sm:col-span-3">
                <label className="text-xs font-medium text-stone-500">Nom du lien (optionnel)</label>
                <input
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  placeholder="ex : Famille"
                  className="w-full mt-1 px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none text-sm"
                />
              </div>
              <div className="sm:col-span-2">
                <label className="text-xs font-medium text-stone-500">Mot de passe (optionnel)</label>
                <input
                  type="text"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="aucun"
                  className="w-full mt-1 px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none text-sm"
                />
              </div>
              <div>
                <label className="text-xs font-medium text-stone-500">Expire (jours)</label>
                <input
                  type="number"
                  min="1"
                  value={expiresInDays}
                  onChange={(e) => setExpiresInDays(e.target.value)}
                  placeholder="jamais"
                  className="w-full mt-1 px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none text-sm"
                />
              </div>
            </div>

            {/* Scope: whole event or specific folders */}
            <div className="space-y-2">
              <label className="text-xs font-medium text-stone-500">Portée</label>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setScopeAll(true)}
                  className={`flex-1 px-3 py-1.5 rounded-lg text-sm border ${
                    scopeAll ? "bg-vietnam-red text-white border-vietnam-red" : "bg-white text-stone-600 border-stone-200"
                  }`}
                >
                  Tout l'évènement
                </button>
                <button
                  type="button"
                  onClick={() => setScopeAll(false)}
                  disabled={folders.length === 0}
                  className={`flex-1 px-3 py-1.5 rounded-lg text-sm border disabled:opacity-40 ${
                    !scopeAll ? "bg-vietnam-red text-white border-vietnam-red" : "bg-white text-stone-600 border-stone-200"
                  }`}
                >
                  Dossiers choisis
                </button>
              </div>
              {!scopeAll && (
                <div className="pt-1 space-y-0.5 max-h-48 overflow-y-auto">
                  <p className="text-[11px] text-stone-400">
                    Cocher un dossier inclut automatiquement ses sous-dossiers.
                  </p>
                  {buildFolderTree(folders).map((f) => {
                    const sel = selectedFolderIds.has(f.id);
                    return (
                      <button
                        key={f.id}
                        type="button"
                        onClick={() => toggleFolder(f.id)}
                        style={{ paddingLeft: 8 + f.depth * 16 }}
                        className={`w-full flex items-center gap-1.5 pr-2 py-1 rounded-lg text-xs text-left ${
                          sel ? "bg-vietnam-red/10 text-vietnam-red" : "text-stone-600 hover:bg-stone-50"
                        }`}
                      >
                        <span className={`w-3.5 h-3.5 rounded border flex items-center justify-center flex-shrink-0 ${sel ? "bg-vietnam-red border-vietnam-red text-white" : "border-stone-300 text-transparent"}`}>
                          <Check size={10} />
                        </span>
                        {f.name}
                      </button>
                    );
                  })}
                  {selectedFolderIds.size === 0 && (
                    <span className="text-[11px] text-amber-600">Sélectionnez au moins un dossier.</span>
                  )}
                </div>
              )}
            </div>

            {/* Download permission */}
            <label className="flex items-center gap-2 text-sm text-stone-600 cursor-pointer">
              <input
                type="checkbox"
                checked={canDownload}
                onChange={(e) => setCanDownload(e.target.checked)}
                className="rounded border-stone-300 text-vietnam-red focus:ring-vietnam-red"
              />
              Autoriser le téléchargement (sinon : lecture seule)
            </label>

            <button
              type="submit"
              disabled={creating || (!scopeAll && selectedFolderIds.size === 0)}
              className="flex items-center gap-2 bg-vietnam-red text-white text-sm font-medium px-4 py-2 rounded-lg hover:bg-vietnam-red/90 disabled:opacity-50"
            >
              {creating ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}
              Créer le lien
            </button>
          </form>

          {/* Existing links */}
          <div className="space-y-2">
            {loading ? (
              <div className="flex justify-center py-6">
                <Loader2 className="animate-spin text-stone-300" size={22} />
              </div>
            ) : shares.length === 0 ? (
              <p className="text-sm text-stone-400 text-center py-4">Aucun lien de partage pour l'instant.</p>
            ) : (
              shares.map((s) => {
                const expired = s.expires_at && new Date(s.expires_at) < new Date();
                return (
                  <div key={s.id} className="border border-stone-200 rounded-xl p-3 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <p className="font-medium text-sm text-stone-700 truncate">
                          {s.label || "Lien de partage"}
                        </p>
                        <p className="text-[11px] text-stone-400">
                          {s.has_password ? "🔒 protégé" : "public (lien seul)"}
                          {s.expires_at && (
                            <span className={expired ? "text-red-500" : ""}>
                              {" · "}
                              {expired ? "expiré" : `expire le ${new Date(s.expires_at).toLocaleDateString("fr-FR")}`}
                            </span>
                          )}
                        </p>
                        <p className="text-[11px] text-stone-500 mt-0.5 flex items-center gap-1.5 flex-wrap">
                          <span className="inline-flex items-center gap-1">
                            {s.can_download ? <Download size={11} /> : <Eye size={11} />}
                            {s.can_download ? "Téléchargement" : "Lecture seule"}
                          </span>
                          <span className="text-stone-300">·</span>
                          <span>
                            {s.scope_all
                              ? "tout l'évènement"
                              : s.folder_names.length
                                ? `dossiers : ${s.folder_names.join(", ")}`
                                : "aucun dossier"}
                          </span>
                        </p>
                      </div>
                      <button
                        onClick={() => revoke(s.id)}
                        className="p-1.5 rounded-lg text-stone-300 hover:text-red-500 hover:bg-red-50 flex-shrink-0"
                        title="Révoquer"
                      >
                        <Trash2 size={16} />
                      </button>
                    </div>
                    <div className="flex items-center gap-2">
                      <input
                        readOnly
                        value={shareUrl(s.token)}
                        className="flex-1 min-w-0 px-2 py-1.5 rounded-lg border border-stone-200 bg-stone-50 text-xs text-stone-500"
                      />
                      <button
                        onClick={() => copy(s)}
                        className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-stone-100 hover:bg-stone-200 text-xs text-stone-600 flex-shrink-0"
                      >
                        {copied === s.id ? <Check size={14} className="text-green-600" /> : <Copy size={14} />}
                        {copied === s.id ? "Copié" : "Copier"}
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
