import { useMemo, useState } from "react";
import {
  FolderPlus, Folder as FolderIcon, Pencil, Trash2, Loader2, Check, X,
  Images, FolderInput, Plus,
} from "lucide-react";
import api from "../../api/client";
import type { Folder, Photo } from "../../types";
import { buildFolderTree, descendantIds } from "../../utils/folderTree";

const UNFILED = -1; // virtual "Non classées" bucket
const ALL = null;   // virtual "Toutes" view

export default function Folders({
  tripId,
  folders,
  photos,
  onFoldersChanged,
  onPhotosChanged,
  onPhotoClick,
}: {
  tripId: number;
  folders: Folder[];
  photos: Photo[];
  onFoldersChanged: () => void;
  onPhotosChanged: () => void;
  onPhotoClick: (p: Photo) => void;
}) {
  const [selectedId, setSelectedId] = useState<number | null>(ALL);
  const [busy, setBusy] = useState(false);
  // creatingParent: undefined = not creating; null = new root folder; number = new subfolder
  const [creatingParent, setCreatingParent] = useState<number | null | undefined>(undefined);
  const [newName, setNewName] = useState("");
  const [renamingId, setRenamingId] = useState<number | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [movingId, setMovingId] = useState<number | null>(null); // folder being re-parented
  const [selection, setSelection] = useState<Set<number>>(new Set());

  const tree = useMemo(() => buildFolderTree(folders), [folders]);

  const { countByFolder, unfiledCount } = useMemo(() => {
    const m = new Map<number, number>();
    let unfiled = 0;
    for (const p of photos) {
      if (p.folder_id == null) unfiled += 1;
      else m.set(p.folder_id, (m.get(p.folder_id) ?? 0) + 1);
    }
    return { countByFolder: m, unfiledCount: unfiled };
  }, [photos]);

  const visiblePhotos = useMemo(() => {
    if (selectedId === ALL) return photos;
    if (selectedId === UNFILED) return photos.filter((p) => p.folder_id == null);
    return photos.filter((p) => p.folder_id === selectedId);
  }, [photos, selectedId]);

  const createFolder = async () => {
    const name = newName.trim();
    if (!name) return;
    setBusy(true);
    try {
      await api.post(`/api/trips/${tripId}/folders`, { name, parent_id: creatingParent ?? null });
      setNewName("");
      setCreatingParent(undefined);
      onFoldersChanged();
    } finally {
      setBusy(false);
    }
  };

  const renameFolder = async (id: number) => {
    const name = renameValue.trim();
    if (!name) return;
    setBusy(true);
    try {
      await api.patch(`/api/folders/${id}`, { name });
      setRenamingId(null);
      onFoldersChanged();
    } finally {
      setBusy(false);
    }
  };

  const reparent = async (id: number, parentId: number | null) => {
    setBusy(true);
    try {
      await api.patch(`/api/folders/${id}`, { parent_id: parentId });
      setMovingId(null);
      onFoldersChanged();
    } finally {
      setBusy(false);
    }
  };

  const deleteFolder = async (folder: Folder) => {
    if (!confirm(`Supprimer « ${folder.name} » ? Les sous-dossiers remontent d'un niveau et les photos directes sont déclassées (non supprimées).`)) return;
    setBusy(true);
    try {
      await api.delete(`/api/folders/${folder.id}`);
      if (selectedId === folder.id) setSelectedId(ALL);
      onFoldersChanged();
      onPhotosChanged();
    } finally {
      setBusy(false);
    }
  };

  const moveSelection = async (targetFolderId: number | null) => {
    if (selection.size === 0) return;
    setBusy(true);
    try {
      await api.post(`/api/photos/move`, { ids: [...selection], folder_id: targetFolderId });
      setSelection(new Set());
      onPhotosChanged();
      onFoldersChanged();
    } finally {
      setBusy(false);
    }
  };

  const toggleSel = (id: number) =>
    setSelection((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const rowBase = "flex items-center gap-1.5 rounded-lg text-sm transition-colors";

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-2xl font-bold text-stone-800">Dossiers</h2>
        <p className="text-stone-400 mt-1 text-sm">
          Arborescence de l'évènement. Partages et téléchargements s'appliquent récursivement aux sous-dossiers.
        </p>
      </div>

      <div className="bg-white rounded-xl border border-stone-200 p-3 space-y-1">
        {/* Virtual views */}
        <button
          onClick={() => { setSelectedId(ALL); setSelection(new Set()); }}
          className={`${rowBase} w-full px-2 py-1.5 ${selectedId === ALL ? "bg-vietnam-red text-white" : "hover:bg-stone-50 text-stone-600"}`}
        >
          <Images size={14} /> Toutes <span className="text-xs opacity-70">{photos.length}</span>
        </button>
        <button
          onClick={() => { setSelectedId(UNFILED); setSelection(new Set()); }}
          className={`${rowBase} w-full px-2 py-1.5 ${selectedId === UNFILED ? "bg-vietnam-red text-white" : "hover:bg-stone-50 text-stone-600"}`}
        >
          <FolderIcon size={14} /> Non classées <span className="text-xs opacity-70">{unfiledCount}</span>
        </button>

        {/* Folder tree */}
        {tree.map((f) => {
          const active = selectedId === f.id;
          const forbidden = descendantIds(folders, f.id); // self + descendants (invalid new parents)
          return (
            <div key={f.id} className="group">
              {renamingId === f.id ? (
                <div className="flex items-center gap-1 px-2 py-1" style={{ paddingLeft: 8 + f.depth * 18 }}>
                  <input
                    autoFocus value={renameValue}
                    onChange={(e) => setRenameValue(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && renameFolder(f.id)}
                    className="w-40 px-2 py-1 text-sm border border-stone-200 rounded outline-none"
                  />
                  <button onClick={() => renameFolder(f.id)} className="text-emerald-600"><Check size={15} /></button>
                  <button onClick={() => setRenamingId(null)} className="text-stone-400"><X size={15} /></button>
                </div>
              ) : (
                <div className="flex items-center" style={{ paddingLeft: f.depth * 18 }}>
                  <button
                    onClick={() => { setSelectedId(f.id); setSelection(new Set()); }}
                    className={`${rowBase} flex-1 px-2 py-1.5 min-w-0 ${active ? "bg-vietnam-red text-white" : "hover:bg-stone-50 text-stone-700"}`}
                  >
                    <FolderIcon size={14} className="flex-shrink-0" />
                    <span className="truncate">{f.name}</span>
                    <span className="text-xs opacity-70">{countByFolder.get(f.id) ?? 0}</span>
                  </button>
                  <div className="flex items-center opacity-0 group-hover:opacity-100 transition-opacity">
                    <button onClick={() => setCreatingParent(f.id)} className="p-1 text-stone-300 hover:text-vietnam-red" title="Ajouter un sous-dossier"><Plus size={13} /></button>
                    <button onClick={() => { setRenamingId(f.id); setRenameValue(f.name); }} className="p-1 text-stone-300 hover:text-stone-600" title="Renommer"><Pencil size={13} /></button>
                    <button onClick={() => setMovingId(movingId === f.id ? null : f.id)} className="p-1 text-stone-300 hover:text-stone-600" title="Déplacer"><FolderInput size={13} /></button>
                    <button onClick={() => deleteFolder(f)} className="p-1 text-stone-300 hover:text-red-500" title="Supprimer"><Trash2 size={13} /></button>
                  </div>
                </div>
              )}

              {/* Inline new-subfolder input */}
              {creatingParent === f.id && (
                <div className="flex items-center gap-1 px-2 py-1" style={{ paddingLeft: 8 + (f.depth + 1) * 18 }}>
                  <input
                    autoFocus value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && createFolder()}
                    placeholder="Nom du sous-dossier"
                    className="w-44 px-2 py-1 text-sm border border-stone-200 rounded outline-none"
                  />
                  <button onClick={createFolder} disabled={busy} className="text-emerald-600">{busy ? <Loader2 size={15} className="animate-spin" /> : <Check size={15} />}</button>
                  <button onClick={() => { setCreatingParent(undefined); setNewName(""); }} className="text-stone-400"><X size={15} /></button>
                </div>
              )}

              {/* Inline re-parent select */}
              {movingId === f.id && (
                <div className="flex items-center gap-2 px-2 py-1 text-xs" style={{ paddingLeft: 8 + f.depth * 18 }}>
                  <span className="text-stone-500">Déplacer vers :</span>
                  <select
                    defaultValue=""
                    onChange={(e) => reparent(f.id, e.target.value === "" ? null : parseInt(e.target.value, 10))}
                    className="px-2 py-1 rounded border border-stone-200 text-stone-700 outline-none"
                  >
                    <option value="">Racine</option>
                    {tree.filter((t) => !forbidden.has(t.id)).map((t) => (
                      <option key={t.id} value={t.id}>{"  ".repeat(t.depth)}{t.name}</option>
                    ))}
                  </select>
                  <button onClick={() => setMovingId(null)} className="text-stone-400"><X size={14} /></button>
                </div>
              )}
            </div>
          );
        })}

        {/* New root folder */}
        {creatingParent === null ? (
          <div className="flex items-center gap-1 px-2 py-1">
            <input
              autoFocus value={newName}
              onChange={(e) => setNewName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && createFolder()}
              placeholder="Nom du dossier"
              className="w-44 px-2 py-1 text-sm border border-stone-200 rounded outline-none"
            />
            <button onClick={createFolder} disabled={busy} className="text-emerald-600">{busy ? <Loader2 size={15} className="animate-spin" /> : <Check size={15} />}</button>
            <button onClick={() => { setCreatingParent(undefined); setNewName(""); }} className="text-stone-400"><X size={15} /></button>
          </div>
        ) : (
          <button
            onClick={() => { setCreatingParent(null); setNewName(""); }}
            className="flex items-center gap-1.5 px-2 py-1.5 mt-1 text-sm text-stone-500 hover:text-vietnam-red"
          >
            <FolderPlus size={14} /> Nouveau dossier
          </button>
        )}
      </div>

      {/* Move-photos toolbar */}
      {selection.size > 0 && (
        <div className="bg-white rounded-xl border border-stone-200 p-3 flex flex-wrap items-center gap-2">
          <span className="text-sm text-stone-500 flex items-center gap-1.5">
            <FolderInput size={15} /> {selection.size} sélectionnée{selection.size > 1 ? "s" : ""} → déplacer vers :
          </span>
          <button onClick={() => moveSelection(null)} disabled={busy} className="px-2.5 py-1 rounded-lg text-xs bg-stone-100 hover:bg-stone-200 text-stone-600">Non classées</button>
          {tree.map((f) => (
            <button key={f.id} onClick={() => moveSelection(f.id)} disabled={busy} className="px-2.5 py-1 rounded-lg text-xs bg-stone-100 hover:bg-stone-200 text-stone-600">
              {"— ".repeat(f.depth)}{f.name}
            </button>
          ))}
          <button onClick={() => setSelection(new Set())} className="text-xs text-stone-400 hover:text-stone-600">Annuler</button>
        </div>
      )}

      {/* Photo grid */}
      {visiblePhotos.length === 0 ? (
        <div className="text-center py-16 text-stone-400">
          <Images size={40} className="mx-auto mb-3 text-stone-300" />
          Aucune photo dans cette vue.
        </div>
      ) : (
        <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-6 gap-2">
          {visiblePhotos.map((photo) => {
            const sel = selection.has(photo.id);
            return (
              <div key={photo.id} className="relative aspect-square rounded-lg overflow-hidden group">
                <img
                  src={photo.thumbnail_path ? `/thumbnails/${photo.thumbnail_path}` : `/photos/${photo.filename}`}
                  alt={photo.location_name || ""}
                  loading="lazy"
                  onClick={() => onPhotoClick(photo)}
                  className="w-full h-full object-cover cursor-pointer transition-transform group-hover:scale-105"
                />
                <button
                  onClick={() => toggleSel(photo.id)}
                  className={`absolute top-1 left-1 w-5 h-5 rounded-md border flex items-center justify-center transition-colors ${
                    sel ? "bg-vietnam-red border-vietnam-red text-white" : "bg-white/70 border-white/80 text-transparent hover:text-stone-400"
                  }`}
                  title="Sélectionner"
                >
                  <Check size={13} />
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
