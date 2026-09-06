import { useCallback, useEffect, useState } from "react";
import {
  X,
  Loader2,
  UserPlus,
  Trash2,
  KeyRound,
  Users as UsersIcon,
  CheckCircle2,
} from "lucide-react";
import api from "../../api/client";
import type { AdminUser } from "../../types";

function formatDate(s: string | null): string {
  if (!s) return "—";
  return new Date(s).toLocaleString("fr-FR", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function AccountsPanel({
  currentUsername,
  onClose,
}: {
  currentUsername: string | null;
  onClose: () => void;
}) {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const [newUsername, setNewUsername] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [creating, setCreating] = useState(false);

  // Reset-password modal state (per-user).
  const [resetFor, setResetFor] = useState<AdminUser | null>(null);
  const [resetPwd, setResetPwd] = useState("");
  const [resetting, setResetting] = useState(false);
  const [resetDone, setResetDone] = useState(false);

  const fetchUsers = useCallback(async () => {
    setLoading(true);
    try {
      const { data } = await api.get<AdminUser[]>("/api/users");
      setUsers(data);
    } catch {
      setError("Chargement des comptes impossible");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchUsers();
  }, [fetchUsers]);

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newUsername.trim() || newPassword.length < 4) return;
    setCreating(true);
    setError(null);
    try {
      await api.post<AdminUser>("/api/users", {
        username: newUsername.trim(),
        password: newPassword,
      });
      setNewUsername("");
      setNewPassword("");
      fetchUsers();
    } catch (err: unknown) {
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data
          ?.detail;
      setError(detail || "Création impossible");
    } finally {
      setCreating(false);
    }
  };

  const remove = async (user: AdminUser) => {
    if (!confirm(`Supprimer le compte « ${user.username} » ?`)) return;
    setBusyId(user.id);
    setError(null);
    try {
      await api.delete(`/api/users/${user.id}`);
      fetchUsers();
    } catch (err: unknown) {
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data
          ?.detail;
      setError(detail || "Suppression impossible");
    } finally {
      setBusyId(null);
    }
  };

  const resetPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!resetFor || resetPwd.length < 4) return;
    setResetting(true);
    setError(null);
    try {
      await api.patch(`/api/users/${resetFor.id}/password`, {
        password: resetPwd,
      });
      setResetDone(true);
      setTimeout(() => {
        setResetFor(null);
        setResetPwd("");
        setResetDone(false);
        fetchUsers();
      }, 1200);
    } catch (err: unknown) {
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data
          ?.detail;
      setError(detail || "Réinitialisation impossible");
    } finally {
      setResetting(false);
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
            <UsersIcon size={18} className="text-vietnam-red" />
            <h2 className="font-semibold text-stone-800">Comptes administrateurs</h2>
          </div>
          <button onClick={onClose} className="p-1 text-stone-400 hover:text-stone-600">
            <X size={20} />
          </button>
        </header>

        <div className="px-6 py-4 space-y-5 max-h-[70vh] overflow-y-auto">
          {error && (
            <p className="text-sm text-red-600 bg-red-50 border border-red-100 rounded-lg px-3 py-2">
              {error}
            </p>
          )}

          {/* List */}
          <div className="space-y-2">
            {loading ? (
              <div className="flex items-center gap-2 text-sm text-stone-400 py-6 justify-center">
                <Loader2 size={16} className="animate-spin" /> Chargement…
              </div>
            ) : users.length === 0 ? (
              <p className="text-sm text-stone-400">Aucun compte.</p>
            ) : (
              users.map((u) => {
                const isSelf = u.username === currentUsername;
                return (
                  <div
                    key={u.id}
                    className="flex items-center justify-between gap-3 px-3 py-2 rounded-lg border border-stone-100 hover:border-stone-200 transition-colors"
                  >
                    <div>
                      <p className="font-medium text-stone-800 text-sm">
                        {u.username}
                        {isSelf && (
                          <span className="ml-2 text-[10px] uppercase tracking-wide text-vietnam-red">
                            vous
                          </span>
                        )}
                      </p>
                      <p className="text-[11px] text-stone-400 mt-0.5">
                        Créé le {formatDate(u.created_at)} · Dernière connexion {formatDate(u.last_login_at)}
                      </p>
                    </div>
                    <div className="flex items-center gap-1">
                      <button
                        onClick={() => {
                          setResetFor(u);
                          setResetPwd("");
                          setResetDone(false);
                        }}
                        className="flex items-center gap-1 px-2 py-1 rounded-md text-xs text-stone-500 hover:text-stone-700 hover:bg-stone-100"
                        title="Réinitialiser le mot de passe"
                      >
                        <KeyRound size={13} />
                        <span className="hidden sm:inline">Mot de passe</span>
                      </button>
                      <button
                        disabled={busyId === u.id || isSelf}
                        onClick={() => remove(u)}
                        className="flex items-center gap-1 px-2 py-1 rounded-md text-xs text-red-500 hover:text-red-700 hover:bg-red-50 disabled:opacity-30 disabled:cursor-not-allowed"
                        title={isSelf ? "Vous ne pouvez pas supprimer votre propre compte" : "Supprimer"}
                      >
                        {busyId === u.id ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>

          {/* New user form */}
          <form
            onSubmit={create}
            className="bg-stone-50 rounded-xl border border-stone-100 p-4 space-y-3"
          >
            <div className="flex items-center gap-2">
              <UserPlus size={15} className="text-stone-400" />
              <p className="text-sm font-medium text-stone-700">Nouveau compte</p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              <input
                type="text"
                value={newUsername}
                onChange={(e) => setNewUsername(e.target.value)}
                placeholder="utilisateur (ex. gaelle)"
                className="px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none text-sm"
              />
              <input
                type="password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder="mot de passe (≥ 4 caractères)"
                className="px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none text-sm"
              />
            </div>
            <button
              type="submit"
              disabled={creating || !newUsername.trim() || newPassword.length < 4}
              className="w-full flex items-center justify-center gap-2 bg-vietnam-red text-white font-medium py-2 rounded-lg hover:bg-vietnam-red/90 disabled:opacity-50 text-sm"
            >
              {creating && <Loader2 size={14} className="animate-spin" />}
              Créer le compte
            </button>
          </form>
        </div>
      </div>

      {/* Reset-password sub-modal */}
      {resetFor && (
        <div
          className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4"
          onClick={() => setResetFor(null)}
        >
          <form
            onSubmit={resetPassword}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-sm bg-white rounded-2xl shadow-xl border border-stone-200 p-6 space-y-4"
          >
            <div>
              <p className="text-sm font-medium text-stone-700">
                Nouveau mot de passe pour <span className="text-vietnam-red">{resetFor.username}</span>
              </p>
            </div>
            <input
              type="password"
              value={resetPwd}
              onChange={(e) => setResetPwd(e.target.value)}
              autoFocus
              placeholder="≥ 4 caractères"
              className="w-full px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none text-sm"
            />
            {resetDone ? (
              <p className="text-sm text-emerald-600 flex items-center gap-1">
                <CheckCircle2 size={14} /> Mot de passe mis à jour
              </p>
            ) : (
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setResetFor(null)}
                  className="flex-1 px-3 py-2 rounded-lg border border-stone-200 text-stone-600 hover:bg-stone-50 text-sm"
                >
                  Annuler
                </button>
                <button
                  type="submit"
                  disabled={resetting || resetPwd.length < 4}
                  className="flex-1 flex items-center justify-center gap-2 bg-vietnam-red text-white font-medium py-2 rounded-lg hover:bg-vietnam-red/90 disabled:opacity-50 text-sm"
                >
                  {resetting && <Loader2 size={14} className="animate-spin" />}
                  Mettre à jour
                </button>
              </div>
            )}
          </form>
        </div>
      )}
    </div>
  );
}
