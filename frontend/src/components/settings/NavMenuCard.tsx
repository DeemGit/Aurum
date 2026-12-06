import { useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { GripVertical } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/Card";
import { NAV_SETTINGS_PATH, useNavPrefs } from "@/lib/navPrefs";
import { useTranslation } from "@/lib/i18n";
import { cn } from "@/lib/utils";

function reorder<T>(list: T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= list.length || to >= list.length) return list;
  const next = [...list];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
}

/** Settings card: drag to reorder sidebar items, checkbox to show/hide. */
export function NavMenuCard() {
  const { t } = useTranslation();
  const { catalogue, prefs, updateNavPrefs } = useNavPrefs();
  const listRef = useRef<HTMLUListElement>(null);
  const [draggingPath, setDraggingPath] = useState<string | null>(null);
  const dragFromRef = useRef<number | null>(null);
  const pointerIdRef = useRef<number | null>(null);

  const hidden = new Set(prefs.hidden);

  function moveRow(from: number, to: number) {
    if (from === to) return;
    updateNavPrefs({ order: reorder(prefs.order, from, to) });
  }

  function setVisible(path: string, visible: boolean) {
    if (path === NAV_SETTINGS_PATH) return;
    const nextHidden = visible
      ? prefs.hidden.filter((item) => item !== path)
      : prefs.hidden.includes(path)
        ? prefs.hidden
        : [...prefs.hidden, path];
    updateNavPrefs({ hidden: nextHidden });
  }

  function indexFromClientY(clientY: number): number {
    const list = listRef.current;
    if (!list) return 0;
    const rows = Array.from(list.querySelectorAll<HTMLElement>("[data-nav-path]"));
    if (rows.length === 0) return 0;
    for (let i = 0; i < rows.length; i++) {
      const rect = rows[i].getBoundingClientRect();
      const mid = rect.top + rect.height / 2;
      if (clientY < mid) return i;
    }
    return rows.length - 1;
  }

  function handlePointerDown(event: ReactPointerEvent<HTMLButtonElement>, index: number, path: string) {
    if (event.button !== 0) return;
    event.preventDefault();
    dragFromRef.current = index;
    pointerIdRef.current = event.pointerId;
    setDraggingPath(path);
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function handlePointerMove(event: ReactPointerEvent<HTMLButtonElement>) {
    if (pointerIdRef.current !== event.pointerId || dragFromRef.current == null) return;
    const to = indexFromClientY(event.clientY);
    const from = dragFromRef.current;
    if (to !== from) {
      moveRow(from, to);
      dragFromRef.current = to;
    }
  }

  function handlePointerUp(event: ReactPointerEvent<HTMLButtonElement>) {
    if (pointerIdRef.current !== event.pointerId) return;
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      /* already released */
    }
    pointerIdRef.current = null;
    dragFromRef.current = null;
    setDraggingPath(null);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settings.navMenu")}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-text-secondary">{t("settings.navMenuHint")}</p>
        <ul ref={listRef} className="divide-y divide-gridline rounded-lg border border-border">
          {catalogue.map((item, index) => {
            const locked = item.to === NAV_SETTINGS_PATH;
            const visible = locked || !hidden.has(item.to);
            const Icon = item.icon;
            return (
              <li
                key={item.to}
                data-nav-path={item.to}
                className={cn(
                  "flex items-center gap-2 px-2 py-2 sm:gap-3 sm:px-3",
                  draggingPath === item.to && "bg-surface-2"
                )}
              >
                <button
                  type="button"
                  aria-label={t("settings.navDragHandle")}
                  className="touch-none shrink-0 cursor-grab rounded-md p-1.5 text-text-muted hover:bg-surface-2 hover:text-text-primary active:cursor-grabbing"
                  onPointerDown={(event) => handlePointerDown(event, index, item.to)}
                  onPointerMove={handlePointerMove}
                  onPointerUp={handlePointerUp}
                  onPointerCancel={handlePointerUp}
                >
                  <GripVertical size={16} />
                </button>
                <Icon size={16} className="shrink-0 text-text-secondary" />
                <span className="min-w-0 flex-1 truncate text-sm text-text-primary">
                  {t(item.labelKey)}
                </span>
                <label className="flex shrink-0 items-center gap-2 text-xs text-text-secondary">
                  <span className="hidden sm:inline">{t("settings.navVisible")}</span>
                  <input
                    type="checkbox"
                    className="size-4 accent-[var(--series-1)]"
                    checked={visible}
                    disabled={locked}
                    onChange={(event) => setVisible(item.to, event.target.checked)}
                  />
                </label>
              </li>
            );
          })}
        </ul>
      </CardContent>
    </Card>
  );
}
