import { useCallback, useEffect, useState } from "react";
import { X, Link2, Copy, Check, Trash2, Loader2, Plus } from "lucide-react";
import api from "../../api/client";
import type { Share } from "../../types";

function shareUrl(token: string): string {
  return `${window.location.origin}/s/${token}`;
}

export default function ShareManager({
  tripId,
  tripName,
  onClose,
}: {
  tripId: number;
  tripName: string;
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

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreating(true);
    try {
      await api.post(`/api/trips/${tripId}/shares`, {
        label: label.trim() || null,
        password: password || null,
        expires_in_days: expiresInDays ? parseInt(expiresInDays, 10) : null,
      });
      setLabel("");
      setPassword("");
      setExpiresInDays("");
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
            Crée un lien secret en lecture seule. Toute personne ayant le lien (et le mot de passe, s'il y en a un)
            pourra voir ce voyage, sans compte. Les visages et la gestion restent privés.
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
            <button
              type="submit"
              disabled={creating}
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
