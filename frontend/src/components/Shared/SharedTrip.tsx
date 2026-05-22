import { useCallback, useEffect, useState } from "react";
import { Map as MapIcon, BookOpen, MapPin, Lock, Loader2, X, ChevronLeft, ChevronRight } from "lucide-react";
import api from "../../api/client";
import TripMap from "../Map/TripMap";
import type { Trip, Photo, ShareInfo } from "../../types";

const SKIP = { headers: { "x-mn-skip-auth-redirect": "1" } };

type Phase = "loading" | "locked" | "ready" | "invalid";

export default function SharedTrip({ token }: { token: string }) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [info, setInfo] = useState<ShareInfo | null>(null);
  const [password, setPassword] = useState("");
  const [unlockError, setUnlockError] = useState<string | null>(null);
  const [unlocking, setUnlocking] = useState(false);

  const [trip, setTrip] = useState<Trip | null>(null);
  const [photos, setPhotos] = useState<Photo[]>([]);
  const [view, setView] = useState<"map" | "timeline">("map");
  const [selected, setSelected] = useState<Photo | null>(null);

  // Load the trip + photos once we have access (cookie present).
  const loadTrip = useCallback(async () => {
    try {
      const { data: t } = await api.get<Trip>(`/api/shares/${token}/trip`, SKIP);
      setTrip(t);
      const pageSize = 500;
      const all: Photo[] = [];
      for (let offset = 0; ; offset += pageSize) {
        const { data } = await api.get<Photo[]>(
          `/api/trips/${t.id}/photos?limit=${pageSize}&offset=${offset}`,
          SKIP
        );
        all.push(...data);
        if (data.length < pageSize) break;
      }
      setPhotos(all);
      setPhase("ready");
    } catch {
      // Not yet unlocked (401) — fall back to the lock screen.
      setPhase("locked");
    }
  }, [token]);

  // Initial: fetch share metadata, then try to load the trip (in case the
  // visitor already unlocked it, or it has no password).
  useEffect(() => {
    (async () => {
      try {
        const { data } = await api.get<ShareInfo>(`/api/shares/${token}`, SKIP);
        setInfo(data);
        if (!data.valid) {
          setPhase("invalid");
          return;
        }
        await loadTrip();
      } catch {
        setPhase("invalid");
      }
    })();
  }, [token, loadTrip]);

  const unlock = async (e: React.FormEvent) => {
    e.preventDefault();
    setUnlocking(true);
    setUnlockError(null);
    try {
      await api.post(`/api/shares/${token}/unlock`, { password: password || null }, SKIP);
      setPhase("loading");
      await loadTrip();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setUnlockError(detail || "Déverrouillage impossible");
    } finally {
      setUnlocking(false);
    }
  };

  const navigate = (dir: 1 | -1) => {
    setSelected((cur) => {
      if (!cur) return cur;
      const idx = photos.findIndex((p) => p.id === cur.id);
      if (idx === -1) return cur;
      return photos[idx + dir] ?? cur;
    });
  };

  if (phase === "loading") {
    return (
      <div className="min-h-screen flex items-center justify-center bg-stone-50">
        <Loader2 className="animate-spin text-vietnam-red" size={28} />
      </div>
    );
  }

  if (phase === "invalid") {
    return (
      <div className="min-h-screen flex items-center justify-center bg-stone-50 px-4">
        <div className="text-center space-y-2">
          <h1 className="text-xl font-bold text-stone-800">Lien indisponible</h1>
          <p className="text-stone-400">Ce lien de partage n'existe plus ou a expiré.</p>
        </div>
      </div>
    );
  }

  if (phase === "locked") {
    return (
      <div className="min-h-screen flex items-center justify-center bg-stone-50 px-4">
        <form onSubmit={unlock} className="w-full max-w-sm bg-white rounded-2xl shadow-lg border border-stone-200 p-8 space-y-6">
          <div className="text-center space-y-2">
            <div className="w-12 h-12 mx-auto rounded-full bg-vietnam-red/10 flex items-center justify-center">
              <Lock className="text-vietnam-red" size={22} />
            </div>
            <h1 className="text-lg font-bold text-stone-800">{info?.trip_name || "Voyage partagé"}</h1>
            <p className="text-sm text-stone-400">Ce voyage est protégé par un mot de passe.</p>
          </div>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoFocus
            className="w-full px-3 py-2 rounded-lg border border-stone-200 focus:border-vietnam-red focus:ring-1 focus:ring-vietnam-red outline-none"
            placeholder="Mot de passe"
          />
          {unlockError && <p className="text-sm text-red-600">{unlockError}</p>}
          <button
            type="submit"
            disabled={unlocking}
            className="w-full flex items-center justify-center gap-2 bg-vietnam-red text-white font-medium py-2.5 rounded-lg hover:bg-vietnam-red/90 disabled:opacity-50 transition-colors"
          >
            {unlocking && <Loader2 size={16} className="animate-spin" />}
            Accéder au voyage
          </button>
        </form>
      </div>
    );
  }

  // phase === "ready"
  if (!trip) return null;

  return (
    <div className="h-screen flex flex-col bg-stone-50">
      <header className="bg-white border-b border-stone-200 px-4 py-3 flex-shrink-0">
        <div className="max-w-7xl mx-auto flex items-center justify-between">
          <div>
            <h1 className="text-lg font-bold text-stone-800 leading-tight">{trip.name}</h1>
            <p className="text-[11px] text-stone-400 leading-tight flex items-center gap-1">
              <MapPin size={9} />
              {trip.country}
              <span className="ml-2 text-stone-300">· {photos.length} photos · partagé en lecture seule</span>
            </p>
          </div>
          <nav className="flex bg-stone-100 rounded-lg p-0.5">
            {([
              { id: "map" as const, label: "Carte", icon: MapIcon },
              { id: "timeline" as const, label: "Journal", icon: BookOpen },
            ]).map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                onClick={() => setView(id)}
                className={`flex items-center gap-1.5 px-3 py-1.5 rounded-md text-sm font-medium transition-all ${
                  view === id ? "bg-white text-vietnam-red shadow-sm" : "text-stone-500 hover:text-stone-700"
                }`}
              >
                <Icon size={16} />
                <span className="hidden sm:inline">{label}</span>
              </button>
            ))}
          </nav>
        </div>
      </header>

      <main className="flex-1 overflow-hidden">
        {view === "map" && (
          <div className="h-full p-4">
            <div className="h-full rounded-2xl overflow-hidden shadow-lg border border-stone-200">
              <TripMap
                photos={photos}
                centerLat={trip.center_lat}
                centerLng={trip.center_lng}
                centerZoom={trip.center_zoom}
                onPhotoClick={setSelected}
              />
            </div>
          </div>
        )}

        {view === "timeline" && (
          <div className="h-full overflow-y-auto p-4">
            <div className="max-w-4xl mx-auto grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2">
              {photos.map((p) => (
                <button
                  key={p.id}
                  onClick={() => setSelected(p)}
                  className="aspect-square overflow-hidden rounded-lg bg-stone-100 hover:opacity-90 transition-opacity"
                >
                  <img
                    src={p.thumbnail_path ? `/thumbnails/${p.thumbnail_path}` : `/photos/${p.filename}`}
                    alt={p.location_name || ""}
                    loading="lazy"
                    className="w-full h-full object-cover"
                  />
                </button>
              ))}
            </div>
          </div>
        )}
      </main>

      {/* Minimal read-only lightbox (no edit / delete / faces). */}
      {selected && (() => {
        const idx = photos.findIndex((p) => p.id === selected.id);
        return (
          <div className="fixed inset-0 z-50 bg-black/90 flex items-center justify-center" onClick={() => setSelected(null)}>
            <button className="absolute top-4 right-4 text-white/80 hover:text-white" onClick={() => setSelected(null)}>
              <X size={28} />
            </button>
            {idx > 0 && (
              <button
                className="absolute left-4 text-white/80 hover:text-white"
                onClick={(e) => { e.stopPropagation(); navigate(-1); }}
              >
                <ChevronLeft size={36} />
              </button>
            )}
            {idx >= 0 && idx < photos.length - 1 && (
              <button
                className="absolute right-4 text-white/80 hover:text-white"
                onClick={(e) => { e.stopPropagation(); navigate(1); }}
              >
                <ChevronRight size={36} />
              </button>
            )}
            <figure className="max-w-[90vw] max-h-[90vh] flex flex-col items-center" onClick={(e) => e.stopPropagation()}>
              <img
                src={`/photos/${selected.filename}`}
                alt={selected.location_name || ""}
                className="max-w-[90vw] max-h-[80vh] object-contain rounded-lg"
              />
              {(selected.location_name || selected.ai_description) && (
                <figcaption className="mt-3 text-center text-white/80 max-w-2xl px-4">
                  {selected.location_name && <p className="font-medium">{selected.location_name}</p>}
                  {selected.ai_description && <p className="text-sm text-white/60 mt-1">{selected.ai_description}</p>}
                </figcaption>
              )}
            </figure>
          </div>
        );
      })()}
    </div>
  );
}
