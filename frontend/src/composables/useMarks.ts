import { computed, ref, shallowRef } from "vue";
import { getLibraryMarkDetail, setLibraryMark, setLibraryMarkDetail } from "../api";
import { t } from "../i18n";
import type { LibraryMark } from "../types";
import { errorMessage } from "./formatters";

/**
 * Frozen default mark shared by every unmarked row to avoid per-row object
 * allocations during table rendering.
 */
export const EMPTY_MARK: Readonly<LibraryMark> = Object.freeze({
  watched: false,
  wanted: false,
});

export const MARK_STATUSES: readonly { value: string; label: string }[] = [
  { value: "neu", label: "New" },
  { value: "schauen", label: "To watch" },
  { value: "gesehen", label: "Seen" },
  { value: "kein_interesse", label: "No interest" },
];

export const MARK_EDITOR_STATUSES = MARK_STATUSES.filter((option) => option.value !== "neu");

export function statusLabel(value?: string | null): string {
  const option = MARK_STATUSES.find((entry) => entry.value === value);
  return option ? t(option.label) : "—";
}

export interface MarkEditorState {
  path: string;
  name: string;
  key: string;
  rating: number | null;
  status: string | null;
  note: string;
  loading: boolean;
  busy: boolean;
  error: string;
}

export interface UseMarksOptions {
  onError?: (message: string) => void;
  onWorkFieldsSaved?: (key: string, fields: { rating: number | null; status: string | null }) => void;
}

/**
 * Per-account work ratings, watch status, notes (mark editor), and
 * watched / wanted marks keyed by the work's Avior name key.
 */
export function useMarks(options: UseMarksOptions = {}) {
  const libraryMarks = shallowRef<Record<string, LibraryMark>>({});

  function marksFor(key?: string | null): Readonly<LibraryMark> {
    if (!key) return EMPTY_MARK;
    return libraryMarks.value[key] ?? EMPTY_MARK;
  }

  function applyMarks(map: Record<string, LibraryMark>): void {
    libraryMarks.value = map;
  }

  async function toggleLibraryMark(
    row: { path?: string | null; mark_key?: string | null },
    field: "watched" | "wanted",
  ): Promise<void> {
    const path = row.path ?? "";
    const key = row.mark_key ?? "";
    if (!path || !key) return;
    const before = marksFor(key);
    const next: LibraryMark = { watched: before.watched, wanted: before.wanted, [field]: !before[field] };
    libraryMarks.value = { ...libraryMarks.value, [key]: next };
    try {
      const saved = await setLibraryMark(path, { [field]: next[field] });
      libraryMarks.value = {
        ...libraryMarks.value,
        [saved.key]: { watched: saved.watched, wanted: saved.wanted },
      };
    } catch (error) {
      libraryMarks.value = { ...libraryMarks.value, [key]: { watched: before.watched, wanted: before.wanted } };
      options.onError?.(errorMessage(error));
    }
  }

  const markStatusFilters = computed(() => [
    { value: null, title: t("Any status") },
    ...MARK_STATUSES.map((option) => ({ value: option.value, title: t(option.label) })),
  ]);

  const markEditor = ref<MarkEditorState | null>(null);

  async function openMarkEditor(row: {
    path?: string | null;
    name?: string | null;
    title?: string | null;
  }): Promise<void> {
    const path = row.path ?? "";
    if (!path) return;
    markEditor.value = {
      path,
      name: row.name ?? row.title ?? path,
      key: "",
      rating: null,
      status: null,
      note: "",
      loading: true,
      busy: false,
      error: "",
    };
    try {
      const detail = await getLibraryMarkDetail(path);
      if (!markEditor.value || markEditor.value.path !== path) return;
      markEditor.value = {
        ...markEditor.value,
        key: detail.key,
        rating: detail.rating,
        status: detail.status,
        note: detail.note ?? "",
        loading: false,
      };
    } catch (error) {
      if (!markEditor.value || markEditor.value.path !== path) return;
      markEditor.value = { ...markEditor.value, loading: false, error: errorMessage(error) };
    }
  }

  async function saveMarkEditor(): Promise<void> {
    const editor = markEditor.value;
    if (!editor) return;
    editor.busy = true;
    editor.error = "";
    try {
      const saved = await setLibraryMarkDetail(editor.path, {
        rating: editor.rating,
        status: editor.status,
        note: editor.note.trim() || null,
      });
      options.onWorkFieldsSaved?.(saved.key, { rating: saved.rating, status: saved.status });
      markEditor.value = null;
    } catch (error) {
      editor.error = errorMessage(error);
    } finally {
      editor.busy = false;
    }
  }

  function closeMarkEditor(): void {
    markEditor.value = null;
  }

  return {
    EMPTY_MARK,
    MARK_STATUSES,
    MARK_EDITOR_STATUSES,
    markStatusFilters,
    statusLabel,
    libraryMarks,
    marksFor,
    applyMarks,
    toggleLibraryMark,
    markEditor,
    openMarkEditor,
    saveMarkEditor,
    closeMarkEditor,
  };
}

export type MarksState = ReturnType<typeof useMarks>;
