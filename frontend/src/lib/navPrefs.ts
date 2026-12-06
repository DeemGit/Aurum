import { useSyncExternalStore } from "react";
import { NAV_ITEMS, type NavItem } from "@/lib/navigation";

const STORAGE_KEY = "aurum:nav-prefs";

/** Settings must stay reachable so the user can restore hidden items. */
export const NAV_SETTINGS_PATH = "/settings";

export interface NavPrefs {
  /** Paths (`NavItem.to`) in display order. */
  order: string[];
  /** Paths hidden from the sidebar (Settings is never stored here). */
  hidden: string[];
}

function defaultOrder(): string[] {
  return NAV_ITEMS.map((item) => item.to);
}

function emptyPrefs(): NavPrefs {
  return { order: defaultOrder(), hidden: [] };
}

function knownPaths(): Set<string> {
  return new Set(NAV_ITEMS.map((item) => item.to));
}

/** Merge stored prefs with the current NAV_ITEMS catalogue. */
export function normalizeNavPrefs(raw: NavPrefs | null | undefined): NavPrefs {
  const known = knownPaths();
  const orderSource = raw?.order?.length ? raw.order : defaultOrder();
  const order: string[] = [];
  const seen = new Set<string>();
  for (const path of orderSource) {
    if (!known.has(path) || seen.has(path)) continue;
    order.push(path);
    seen.add(path);
  }
  for (const path of defaultOrder()) {
    if (seen.has(path)) continue;
    order.push(path);
    seen.add(path);
  }
  const hidden = (raw?.hidden ?? []).filter(
    (path) => known.has(path) && path !== NAV_SETTINGS_PATH
  );
  return { order, hidden };
}

function readStored(): NavPrefs {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return emptyPrefs();
    const parsed = JSON.parse(raw) as Partial<NavPrefs>;
    return normalizeNavPrefs({
      order: Array.isArray(parsed.order) ? parsed.order.filter((x) => typeof x === "string") : [],
      hidden: Array.isArray(parsed.hidden) ? parsed.hidden.filter((x) => typeof x === "string") : [],
    });
  } catch {
    return emptyPrefs();
  }
}

let currentPrefs: NavPrefs = readStored();
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((listener) => listener());
}

export function getNavPrefs(): NavPrefs {
  return currentPrefs;
}

export function setNavPrefs(next: NavPrefs): void {
  const normalized = normalizeNavPrefs(next);
  currentPrefs = normalized;
  localStorage.setItem(STORAGE_KEY, JSON.stringify(normalized));
  emit();
}

export function updateNavPrefs(patch: Partial<NavPrefs>): void {
  setNavPrefs({
    order: patch.order ?? currentPrefs.order,
    hidden: patch.hidden ?? currentPrefs.hidden,
  });
}

/** All catalogue items in preference order (including hidden) — for the settings editor. */
export function orderedNavCatalogue(prefs: NavPrefs = currentPrefs): NavItem[] {
  const byPath = new Map(NAV_ITEMS.map((item) => [item.to, item]));
  const normalized = normalizeNavPrefs(prefs);
  return normalized.order
    .map((path) => byPath.get(path))
    .filter((item): item is NavItem => item != null);
}

/** Visible sidebar items in preference order. Settings is never omitted. */
export function resolveNavItems(prefs: NavPrefs = currentPrefs): NavItem[] {
  const normalized = normalizeNavPrefs(prefs);
  const hidden = new Set(normalized.hidden);
  return orderedNavCatalogue(normalized).filter(
    (item) => item.to === NAV_SETTINGS_PATH || !hidden.has(item.to)
  );
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useNavPrefs() {
  const prefs = useSyncExternalStore(subscribe, () => currentPrefs);
  return {
    prefs,
    setNavPrefs,
    updateNavPrefs,
    items: resolveNavItems(prefs),
    catalogue: orderedNavCatalogue(prefs),
  };
}
