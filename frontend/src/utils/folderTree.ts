import type { Folder } from "../types";

export interface FolderNode extends Folder {
  depth: number;
}

/**
 * Flatten a folder forest into a pre-order list carrying each node's depth.
 * Siblings are sorted by (position, name). A folder whose parent is absent from
 * the input (e.g. a visitor only sees a granted sub-tree) is treated as a root,
 * so it still shows up.
 */
export function buildFolderTree(folders: Folder[]): FolderNode[] {
  const present = new Set(folders.map((f) => f.id));
  const childrenOf = new Map<number, Folder[]>();
  const roots: Folder[] = [];
  for (const f of folders) {
    if (f.parent_id != null && present.has(f.parent_id)) {
      const list = childrenOf.get(f.parent_id) ?? [];
      list.push(f);
      childrenOf.set(f.parent_id, list);
    } else {
      roots.push(f);
    }
  }
  // Alphanumeric (natural) order so "2" sorts before "10".
  const sortFn = (a: Folder, b: Folder) =>
    a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" });
  roots.sort(sortFn);
  for (const list of childrenOf.values()) list.sort(sortFn);

  const out: FolderNode[] = [];
  const walk = (f: Folder, depth: number) => {
    out.push({ ...f, depth });
    for (const c of childrenOf.get(f.id) ?? []) walk(c, depth + 1);
  };
  for (const r of roots) walk(r, 0);
  return out;
}

/** A folder id plus all of its descendants — used to forbid cyclic re-parenting. */
export function descendantIds(folders: Folder[], id: number): Set<number> {
  const childrenOf = new Map<number, number[]>();
  for (const f of folders) {
    if (f.parent_id != null) {
      const list = childrenOf.get(f.parent_id) ?? [];
      list.push(f.id);
      childrenOf.set(f.parent_id, list);
    }
  }
  const out = new Set<number>([id]);
  const stack = [id];
  while (stack.length) {
    const cur = stack.pop()!;
    for (const c of childrenOf.get(cur) ?? []) {
      if (!out.has(c)) {
        out.add(c);
        stack.push(c);
      }
    }
  }
  return out;
}
