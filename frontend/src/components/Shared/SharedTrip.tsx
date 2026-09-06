import { useCallback, useEffect, useState } from "react";
import {
  Map as MapIcon, BookOpen, BookImage, FolderTree, MapPin, Lock, Loader2, X, ChevronLeft, ChevronRight,
  ChevronDown, ChevronUp, Calendar, Image as ImageIcon, Download, Folder as FolderIcon, Play,
} from "lucide-react";
import api from "../../api/client";
import TripMap from "../Map/TripMap";
import DownloadsPanel from "../Downloads/DownloadsPanel";
import AlbumPresentation from "../Album/AlbumPresentation";
import { buildFolderTree } from "../../utils/folderTree";
import type {
  Trip, Photo, DayInfo, ShareInfo, TripAccess, Folder, SavedAlbumSummary, SavedAlbumFull,
} from "../../types";

const SKIP = { headers: { "x-mn-skip-auth-redirect": "1" } };

type Phase = "loading" | "locked" | "ready" | "invalid";
type SharedView = "map" | "timeline" | "album" | "folders";

// Visitor-facing menus, in display order. Filtered by the trip's enabled_views.
const VISITOR_VIEWS: { id: SharedView; label: string; icon: typeof MapIcon }[] = [
  { id: "timeline", label: "Journal", icon: BookOpen },
  { id: "map", label: "Carte", icon: MapIcon },
  { id: "folders", label: "Dossiers", icon: FolderTree },
  { id: "album", label: "Album", icon: BookImage },
];

function formatDay(dateStr: string): string {
  return new Date(dateStr + "T00:00:00").toLocaleDateString("fr-FR", {
    weekday: "long",
    day: "numeric",
    month: "long",
  });
}

// Read-only day card: date, locations, AI summary, and that day's photos.
function SharedDayCard({
  day,
  photos,
  onPhotoClick,
}: {
  day: DayInfo;
  photos: Photo[];
  onPhotoClick: (p: Photo) => void;
}) {
  const [expanded, setExpanded] = useState(true);

  const dayPhotos = photos
    .filter((p) => p.taken_at?.startsWith(day.day))
    .sort((a, b) => new Date(a.taken_at!).getTime() - new Date(b.taken_at!).getTime());

  const locations = [...new Set(dayPhotos.map((p) => p.location_name).filter(Boolean))];

  return (
    <div className="bg-white rounded-2xl border border-stone-200 overflow-hidden shadow-sm">
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center justify-between p-5 hover:bg-stone-50 transition-colors"
      >
        <div className="flex items-center gap-3">
          <div className="w-12 h-12 rounded-xl bg-gradient-to-br from-vietnam-red to-red-700 flex items-center justify-center text-white">
            <Calendar size={20} />
          </div>
          <div className="text-left">
            <h3 className="font-semibold text-stone-800 capitalize">{formatDay(day.day)}</h3>
            <div className="flex items-center gap-3 text-xs text-stone-400 mt-0.5">
              <span className="flex items-center gap-1">
                <ImageIcon size={12} />
                {day.photo_count} photo{day.photo_count > 1 ? "s" : ""}
              </span>
              {locations.length > 0 && (
                <span className="flex items-center gap-1">
                  <MapPin size={12} />
                  {locations.slice(0, 2).join(", ")}
                </span>
              )}
            </div>
          </div>
        </div>
        {expanded ? (
          <ChevronUp size={20} className="text-stone-400" />
        ) : (
          <ChevronDown size={20} className="text-stone-400" />
        )}
      </button>

      {expanded && (
        <div className="px-5 pb-5 space-y-4">
          {day.summary && (
            <div className="bg-amber-50 border border-amber-100 rounded-xl p-4">
              <p className="text-sm text-stone-700 leading-relaxed italic">{day.summary}</p>
            </div>
          )}

          <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 gap-2">
            {dayPhotos.map((photo) => (
              <button
                key={photo.id}
                onClick={() => onPhotoClick(photo)}
                className="group relative aspect-square rounded-lg overflow-hidden"
              >
                <img
                  src={photo.thumbnail_path ? `/thumbnails/${photo.thumbnail_path}` : `/photos/${photo.filename}`}
                  alt={photo.location_name || ""}
                  loading="lazy"
                  className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-105"
                />
                {photo.location_name && (
                  <span className="absolute bottom-1 left-1 right-1 text-[10px] text-white truncate opacity-0 group-hover:opacity-100 transition-opacity">
                    {photo.location_name}
                  </span>
                )}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export default function SharedTrip({ token }: { token: string }) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [info, setInfo] = useState<ShareInfo | null>(null);
  const [password, setPassword] = useState("");
  const [unlockError, setUnlockError] = useState<string | null>(null);
  const [unlocking, setUnlocking] = useState(false);

  const [trip, setTrip] = useState<Trip | null>(null);
  const [photos, setPhotos] = useState<Photo[]>([]);
  const [days, setDays] = useState<DayInfo[]>([]);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [albums, setAlbums] = useState<SavedAlbumSummary[]>([]);
  const [access, setAccess] = useState<TripAccess | null>(null);
  const [view, setView] = useState<SharedView>("timeline");
  const [selected, setSelected] = useState<Photo | null>(null);
  const [folderFilter, setFolderFilter] = useState<number | null>(null); // null = all (folders view)
  const [presenting, setPresenting] = useState<SavedAlbumFull | null>(null);
  const [showDownloads, setShowDownloads] = useState(false);

  const canDownload = !!access && (access.download_all || access.download_folders.length > 0);
  const enabledViews = trip?.enabled_views ?? [];
  const availableViews = VISITOR_VIEWS.filter((v) => enabledViews.includes(v.id));

  // Load the trip + photos + days once we have access (cookie present).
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
      const { data: d } = await api.get<DayInfo[]>(`/api/trips/${t.id}/days`, SKIP);
      setDays(d);
      const [{ data: acc }, { data: fld }] = await Promise.all([
        api.get<TripAccess>(`/api/trips/${t.id}/access`, SKIP),
        api.get<Folder[]>(`/api/trips/${t.id}/folders`, SKIP),
      ]);
      setAccess(acc);
      setFolders(fld);

      const enabled = t.enabled_views ?? [];
      const allowed = VISITOR_VIEWS.map((v) => v.id).filter((id) => enabled.includes(id));
      setView((allowed.includes(t.default_view as SharedView) ? t.default_view : allowed[0] || "timeline") as SharedView);
      if (enabled.includes("album")) {
        try {
          const { data: alb } = await api.get<SavedAlbumSummary[]>(`/api/trips/${t.id}/albums`, SKIP);
          setAlbums(alb);
        } catch {
          setAlbums([]);
        }
      }
      setPhase("ready");
    } catch {
      // Not yet unlocked (401) — fall back to the lock screen.
      setPhase("locked");
    }
  }, [token]);

  useEffect(() => {
    (async () => {
      try {
        const { data } = await api.get<ShareInfo>(`/api/shares/${token}`, SKIP);
        setInfo(data);
        if (!data.valid) {
          setPhase("invalid");
          return;
        }
        // Pas de mot de passe sur ce lien → on déverrouille automatiquement
        // pour ne pas montrer un écran "saisissez le mot de passe" vide. Le
        // serveur exige quand même un POST /unlock pour poser le cookie de
        // visiteur, donc on l'envoie sans password avant d'aller plus loin.
        if (!data.requires_password) {
          try {
            await api.post(`/api/shares/${token}/unlock`, { password: null }, SKIP);
          } catch {
            // Si l'unlock échoue (lien révoqué entre-temps, etc.), loadTrip()
            // basculera proprement vers "locked" ou "invalid".
          }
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

  const openAlbum = useCallback(async (albumId: number) => {
    try {
      const { data } = await api.get<SavedAlbumFull>(`/api/albums/${albumId}`, SKIP);
      setPresenting(data);
    } catch {
      // ignore
    }
  }, []);

  const navigate = useCallback((dir: 1 | -1) => {
    setSelected((cur) => {
      if (!cur) return cur;
      const idx = photos.findIndex((p) => p.id === cur.id);
      if (idx === -1) return cur;
      return photos[idx + dir] ?? cur;
    });
  }, [photos]);

  // Keyboard navigation in the lightbox (←/→ to move, Esc to close).
  useEffect(() => {
    if (!selected) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowLeft") navigate(-1);
      else if (e.key === "ArrowRight") navigate(1);
      else if (e.key === "Escape") setSelected(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selected, navigate]);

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
          <div className="flex items-center gap-2">
            {canDownload && (
              <button
                onClick={() => setShowDownloads(true)}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-stone-200 text-stone-500 hover:text-vietnam-red hover:bg-stone-50 text-sm"
                title="Télécharger les photos"
              >
                <Download size={15} />
                <span className="hidden sm:inline">Télécharger</span>
              </button>
            )}
            <nav className="flex bg-stone-100 rounded-lg p-0.5">
              {availableViews.map(({ id, label, icon: Icon }) => (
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
        </div>
      </header>

      {showDownloads && trip && (
        <DownloadsPanel
          tripId={trip.id}
          tripName={trip.name}
          isShare
          shareToken={token}
          folders={folders}
          onClose={() => setShowDownloads(false)}
        />
      )}

      {presenting && (
        <AlbumPresentation
          photos={presenting.photos}
          title={presenting.title}
          description={presenting.description || ""}
          onClose={() => setPresenting(null)}
        />
      )}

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
            <div className="max-w-3xl mx-auto space-y-4">
              {days.length === 0 ? (
                <div className="text-center py-16">
                  <Calendar size={48} className="mx-auto text-stone-300 mb-4" />
                  <p className="text-stone-400 text-lg">Aucune journée à afficher</p>
                </div>
              ) : (
                days.map((day) => (
                  <SharedDayCard key={day.day} day={day} photos={photos} onPhotoClick={setSelected} />
                ))
              )}
            </div>
          </div>
        )}

        {view === "folders" && (
          <div className="h-full overflow-y-auto p-4">
            <div className="max-w-5xl mx-auto space-y-4">
              <div className="flex flex-wrap gap-1.5">
                <button
                  onClick={() => setFolderFilter(null)}
                  className={`px-2.5 py-1 rounded-lg text-xs ${folderFilter === null ? "bg-vietnam-red text-white" : "bg-stone-100 text-stone-600 hover:bg-stone-200"}`}
                >
                  Toutes
                </button>
                {buildFolderTree(folders).map((f) => (
                  <button
                    key={f.id}
                    onClick={() => setFolderFilter(f.id)}
                    className={`px-2.5 py-1 rounded-lg text-xs flex items-center gap-1 ${folderFilter === f.id ? "bg-vietnam-red text-white" : "bg-stone-100 text-stone-600 hover:bg-stone-200"}`}
                  >
                    <FolderIcon size={11} />{"— ".repeat(f.depth)}{f.name}
                  </button>
                ))}
              </div>
              <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-6 gap-2">
                {(folderFilter === null ? photos : photos.filter((p) => p.folder_id === folderFilter)).map((photo) => (
                  <button
                    key={photo.id}
                    onClick={() => setSelected(photo)}
                    className="aspect-square rounded-lg overflow-hidden group"
                  >
                    <img
                      src={photo.thumbnail_path ? `/thumbnails/${photo.thumbnail_path}` : `/photos_web/${photo.web_path}`}
                      alt={photo.location_name || ""}
                      loading="lazy"
                      className="w-full h-full object-cover transition-transform group-hover:scale-105"
                    />
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}

        {view === "album" && (
          <div className="h-full overflow-y-auto p-4">
            <div className="max-w-4xl mx-auto">
              {albums.length === 0 ? (
                <div className="text-center py-16 text-stone-400">
                  <BookImage size={40} className="mx-auto mb-3 text-stone-300" />
                  Aucun album partagé.
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                  {albums.map((a) => (
                    <button
                      key={a.id}
                      onClick={() => openAlbum(a.id)}
                      className="text-left bg-white rounded-2xl border border-stone-200 overflow-hidden shadow-sm hover:shadow-md transition-all"
                    >
                      <div className="h-36 bg-stone-100 relative">
                        {a.cover_thumbnail && (
                          <img src={`/thumbnails/${a.cover_thumbnail}`} alt="" className="w-full h-full object-cover" />
                        )}
                        <span className="absolute inset-0 flex items-center justify-center bg-black/20 opacity-0 hover:opacity-100 transition-opacity">
                          <Play size={28} className="text-white" />
                        </span>
                      </div>
                      <div className="p-3">
                        <p className="font-album text-stone-800 truncate">{a.title}</p>
                        <p className="text-xs text-stone-400">{a.photo_count} photos</p>
                      </div>
                    </button>
                  ))}
                </div>
              )}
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
                src={selected.web_path ? `/photos_web/${selected.web_path}` : `/thumbnails/${selected.thumbnail_path}`}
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
