import { useState } from "react";
import { Lock, Loader2 } from "lucide-react";
import api from "../../api/client";
import type { SessionInfo } from "../../types";

export default function Login({ onSuccess }: { onSuccess: () => void }) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!password || !username) return;
    setLoading(true);
    setError(null);
    try {
      await api.post<SessionInfo>(
        "/api/auth/login",
        { username, password },
        { headers: { "x-mn-skip-auth-redirect": "1" } }
      );
      onSuccess();
    } catch (err: unknown) {
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || "Connexion impossible");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-stone-50 px-4">
      <form
        onSubmit={submit}
        className="w-full max-w-sm bg-white rounded-2xl shadow-lg border border-stone-200 p-8 space-y-6"
      >
        <div className="text-center space-y-2">
          <div className="w-12 h-12 mx-auto rounded-full bg-vietnam-red/10 flex items-center justify-center">
            <Lock className="text-vietnam-red" size={22} />
          </div>
          <h1 className="text-xl font-bold text-stone-800">myNautilus</h1>
          <p className="text-sm text-stone-400">Espace privé — connexion requise</p>
        </div>

        <div className="space-y-1.5">
          <label className="text-xs font-medium text-stone-500">Utilisateur</label>
          <input
            type="text"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            autoFocus
            className="w-full px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none"
            placeholder="admin"
          />
        </div>

        <div className="space-y-1.5">
          <label className="text-xs font-medium text-stone-500">Mot de passe</label>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            className="w-full px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none"
            placeholder="••••••••"
          />
        </div>

        {error && <p className="text-sm text-red-600">{error}</p>}

        <button
          type="submit"
          disabled={loading || !password || !username}
          className="w-full flex items-center justify-center gap-2 bg-vietnam-red text-white font-medium py-2.5 rounded-lg hover:bg-vietnam-red/90 disabled:opacity-50 transition-colors"
        >
          {loading && <Loader2 size={16} className="animate-spin" />}
          Se connecter
        </button>
      </form>
    </div>
  );
}
