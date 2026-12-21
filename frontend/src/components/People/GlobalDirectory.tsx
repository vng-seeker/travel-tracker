import { useState, useEffect, useCallback } from "react";
import {
  ArrowLeft,
  Loader2,
  Users,
  Pencil,
  Trash2,
  Merge,
  Check,
  X,
  Newspaper,
  MapPin,
} from "lucide-react";
import api from "../../api/client";
import type { DirectoryPerson } from "../../types";

interface Props {
  onBack: () => void;
}

export default function GlobalDirectory({ onBack }: Props) {
  const [people, setPeople] = useState<DirectoryPerson[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [mergeTarget, setMergeTarget] = useState<DirectoryPerson | null>(null);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get<DirectoryPerson[]>("/api/people");
      setPeople(data);
      setError(null);
    } catch {
      setError("Impossible de charger l'annuaire.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const saveEdit = async (id: number, name: string, role: string, description: string) => {
    if (!name.trim()) return;
    try {
      await api.put(`/api/people/${id}`, {
        name: name.trim(),
        role: role.trim() || null,
        description: description.trim() || null,
      });
      setEditingId(null);
      await load();
    } catch {
      setError("Enregistrement impossible.");
    }
  };

  const remove = async (p: DirectoryPerson) => {
    if (!window.confirm(`Supprimer « ${p.name} » ? Ses ${p.face_count} visage(s) seront déreconnus (les photos restent).`))
      return;
    try {
      await api.delete(`/api/people/${p.id}`);
      await load();
    } catch {
      setError("Suppression impossible.");
    }
  };

  const doMerge = async (source: DirectoryPerson) => {
    if (!mergeTarget) return;
    if (
      !window.confirm(
        `Fusionner « ${source.name} » dans « ${mergeTarget.name} » ?\nLes visages de « ${source.name} » passent sur « ${mergeTarget.name} », puis « ${source.name} » est supprimée.`
      )
    )
      return;
    try {
      await api.post(`/api/people/${mergeTarget.id}/merge`, { source_id: source.id });
      setMergeTarget(null);
      await load();
    } catch {
      setError("Fusion impossible.");
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center text-stone-400">
        <Loader2 className="animate-spin" />
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-stone-50 pb-24">
      <header className="sticky top-0 z-20 bg-white border-b border-stone-200 px-4 py-3 flex items-center gap-3">
        <button onClick={onBack} className="text-stone-500 hover:text-stone-800" title="Retour">
          <ArrowLeft size={20} />
        </button>
        <div className="flex-1 min-w-0">
          <h1 className="font-semibold text-stone-800 leading-tight flex items-center gap-2">
            <Users size={18} /> Annuaire
          </h1>
          <p className="text-xs text-stone-500">{people.length} personne(s) — voyages + gazette</p>
        </div>
      </header>

      {error && (
        <div className="mx-4 mt-3 px-3 py-2 rounded-lg bg-red-50 border border-red-200 text-red-700 text-sm">
          {error}
        </div>
      )}

      {mergeTarget && (
        <div className="mx-4 mt-3 px-3 py-2 rounded-lg bg-amber-50 border border-amber-200 text-amber-800 text-sm flex items-center gap-2">
          <Merge size={15} />
          <span className="flex-1">
            Choisis la personne à fusionner <strong>dans « {mergeTarget.name} »</strong> (elle sera supprimée).
          </span>
          <button onClick={() => setMergeTarget(null)} className="text-amber-700 hover:text-amber-900" title="Annuler">
            <X size={16} />
          </button>
        </div>
      )}

      {people.length === 0 ? (
        <p className="p-6 text-center text-stone-500">Aucune personne nommée pour l'instant.</p>
      ) : (
        <div className="p-4 space-y-3">
          {people.map((p) => (
            <PersonCard
              key={p.id}
              person={p}
              editing={editingId === p.id}
              mergeMode={!!mergeTarget}
              isMergeTarget={mergeTarget?.id === p.id}
              onEdit={() => setEditingId(p.id)}
              onCancelEdit={() => setEditingId(null)}
              onSave={saveEdit}
              onDelete={() => remove(p)}
              onStartMerge={() => setMergeTarget(p)}
              onPickForMerge={() => doMerge(p)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface CardProps {
  person: DirectoryPerson;
  editing: boolean;
  mergeMode: boolean;
  isMergeTarget: boolean;
  onEdit: () => void;
  onCancelEdit: () => void;
  onSave: (id: number, name: string, role: string, description: string) => void;
  onDelete: () => void;
  onStartMerge: () => void;
  onPickForMerge: () => void;
}

function PersonCard({
  person,
  editing,
  mergeMode,
  isMergeTarget,
  onEdit,
  onCancelEdit,
  onSave,
  onDelete,
  onStartMerge,
  onPickForMerge,
}: CardProps) {
  const [name, setName] = useState(person.name);
  const [role, setRole] = useState(person.role ?? "");
  const [description, setDescription] = useState(person.description ?? "");

  useEffect(() => {
    setName(person.name);
    setRole(person.role ?? "");
    setDescription(person.description ?? "");
  }, [person.id, person.name, person.role, person.description]);

  const crop = person.sample_crops[0];

  return (
    <section
      className={`bg-white rounded-xl border p-3 flex gap-3 ${
        isMergeTarget ? "border-amber-400 ring-1 ring-amber-300" : "border-stone-200"
      }`}
    >
      {crop ? (
        <img src={`/face_crops/${crop}`} alt="" className="w-16 h-16 rounded-lg object-cover bg-stone-100 flex-shrink-0" loading="lazy" />
      ) : (
        <div className="w-16 h-16 rounded-lg bg-stone-100 flex items-center justify-center text-stone-300 flex-shrink-0">
          <Users size={22} />
        </div>
      )}

      <div className="flex-1 min-w-0">
        {editing ? (
          <div className="space-y-1.5">
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Nom"
              className="w-full text-sm px-2 py-1 rounded border border-stone-300 focus:border-stone-500 outline-none"
            />
            <input
              value={role}
              onChange={(e) => setRole(e.target.value)}
              placeholder="Rôle (ex. notre fille)"
              className="w-full text-sm px-2 py-1 rounded border border-stone-200 focus:border-stone-400 outline-none"
            />
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Description (optionnel)"
              rows={2}
              className="w-full text-sm px-2 py-1 rounded border border-stone-200 focus:border-stone-400 outline-none resize-y"
            />
            <div className="flex gap-2">
              <button
                onClick={() => onSave(person.id, name, role, description)}
                className="flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600 text-white text-xs"
              >
                <Check size={13} /> Enregistrer
              </button>
              <button onClick={onCancelEdit} className="flex items-center gap-1 px-2.5 py-1 rounded bg-stone-100 text-stone-600 text-xs">
                <X size={13} /> Annuler
              </button>
            </div>
          </div>
        ) : (
          <>
            <p className="font-medium text-stone-800 leading-tight">{person.name}</p>
            {person.role && <p className="text-xs text-stone-500">{person.role}</p>}
            {person.description && <p className="text-xs text-stone-400 mt-0.5 line-clamp-2">{person.description}</p>}
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-stone-500">
              <span className="flex items-center gap-1">
                <Users size={11} /> {person.face_count}
              </span>
              {person.trips.map((t) => (
                <span key={t.id} className="flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-stone-100 border border-stone-200">
                  <MapPin size={10} /> {t.name}
                </span>
              ))}
              {person.gazette_count > 0 && (
                <span className="flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-sky-50 border border-sky-200 text-sky-700">
                  <Newspaper size={10} /> {person.gazette_count}
                </span>
              )}
            </div>
          </>
        )}
      </div>

      {!editing && (
        <div className="flex flex-col gap-1.5 flex-shrink-0">
          {mergeMode ? (
            isMergeTarget ? (
              <span className="text-xs text-amber-600 px-1">cible</span>
            ) : (
              <button
                onClick={onPickForMerge}
                className="flex items-center gap-1 px-2 py-1 rounded bg-amber-100 text-amber-800 text-xs"
                title="Fusionner cette personne dans la cible"
              >
                <Merge size={12} /> fusionner ici
              </button>
            )
          ) : (
            <>
              <button onClick={onEdit} className="text-stone-400 hover:text-stone-700" title="Modifier">
                <Pencil size={15} />
              </button>
              <button onClick={onStartMerge} className="text-stone-400 hover:text-amber-600" title="Fusionner un doublon dans celle-ci">
                <Merge size={15} />
              </button>
              <button onClick={onDelete} className="text-stone-400 hover:text-red-600" title="Supprimer">
                <Trash2 size={15} />
              </button>
            </>
          )}
        </div>
      )}
    </section>
  );
}
