import { computed, reactive, ref, shallowRef } from "vue";
import {
  discardScrapeCandidates, getScrapeCandidates, HttpRequestError, requestScrapeCandidates,
  startManualScrape, type ScrapeRescrapeJob,
} from "../api";
import type { DataTableColumn } from "../components/ui/types";
import { t, tServer } from "../i18n";
import type { ScrapeCandidate, ScrapeCandidateRequest, ScrapePreview } from "../types";
import { useRowSelection } from "./useRowSelection";

type Result = Pick<ScrapeRescrapeJob, "job_id" | "ok" | "results" | "error">;

export interface ManualScrapeState {
  path?: string;
  index: number;
  total: number;
  preview: ScrapePreview | null;
  loading: boolean;
  error: string;
  confirming: boolean;
  pending: { id: string; path: string } | null;
  rows: ScrapeCandidate[];
  selectedKey: string | null;
  selectedRow: ScrapeCandidate | null;
  series: ScrapeCandidate | null;
  season: number | null;
  suggestion: ScrapeCandidate | null;
  idle: boolean;
  canApply: boolean;
  kinds: Record<ScrapeCandidate["kind"], string>;
  columns: DataTableColumn<ScrapeCandidate>[];
  source(row: ScrapeCandidate): string;
  select(row: ScrapeCandidate): Promise<void>;
  close(): void;
  skip(): Promise<void>;
  request(op: ScrapeCandidateRequest["op"]): Promise<void>;
  episodes(season: number): Promise<void>;
  apply(): Promise<void>;
}

export function useManualScrape(
  poll: () => void,
  applied: (path: string, warning: string | null) => Promise<void>,
) {
  const queue = shallowRef<string[]>([]);
  const index = ref(0);
  const path = computed<string | undefined>(() => queue.value[index.value]);
  const preview = shallowRef<ScrapePreview | null>(null);
  const loading = ref(false);
  const error = ref("");
  const confirming = ref(false);
  const pending = shallowRef<{ id: string; path: string } | null>(null);
  const starting = ref(false);
  const series = shallowRef<ScrapeCandidate | null>(null);
  const season = ref<number | null>(null);
  const suggestion = ref<ScrapeCandidate | null>(null);
  let session = "";
  let selectionVersion = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;

  const rows = computed(() => preview.value?.candidates ?? []);
  const { selectedKey, selectedRow, select: choose, clear } = useRowSelection(() => rows.value, row => row.id);
  const idle = computed(() => !loading.value && !pending.value && !error.value && !!preview.value);
  const canApply = computed(() => idle.value && !!selectedRow.value && selectedRow.value.kind !== "series");
  const kinds = computed(() => ({ movie: t("Movie"), series: t("TV series"), episode: t("Episode") }));
  function source(row: ScrapeCandidate): string {
    return row.tmdb_id ? (row.imdb_id ? "TMDb + OMDb" : "TMDb") : "OMDb";
  }
  const columns = computed<DataTableColumn<ScrapeCandidate>[]>(() => [
    { key: "source", label: t("Source"), sortBy: source },
    { key: "kind", label: t("Type"), sortBy: row => kinds.value[row.kind] },
    { key: "title", label: t("Title"), grow: true },
    ...(preview.value?.view === "episodes" ? [
      { key: "season", label: t("Season"), numeric: true },
      { key: "episode", label: t("Episode"), numeric: true },
    ] : []),
    { key: "year", label: t("Year"), numeric: true },
    { key: "runtime", label: t("Runtime (min)"), numeric: true },
    { key: "score", label: t("Library score"), numeric: true, defaultDesc: true, sortBy: row => [row.score, row.fit] },
    { key: "plot_sim_score", label: t("Plot similarity"), numeric: true },
    { key: "fit", label: t("AI fit"), numeric: true, defaultDesc: true },
    { key: "reason", label: t("Explanation"), grow: true },
  ]);

  function discard(id: string) {
    // Cleanup is best effort. A session that cannot be reached also expires server-side.
    void discardScrapeCandidates(id).catch(() => undefined);
  }

  function reset() {
    selectionVersion++;
    clearTimeout(timer);
    if (session) discard(session);
    session = "";
    preview.value = null;
    series.value = null;
    season.value = null;
    suggestion.value = null;
    loading.value = false;
    error.value = "";
    confirming.value = false;
    clear();
  }

  function close(leaving = false) {
    if (pending.value) {
      if (leaving) queue.value = [];
      return;
    }
    reset();
    queue.value = [];
  }

  async function open(paths: string[]) {
    if (!paths.length || pending.value) return;
    queue.value = [...paths];
    index.value = 0;
    await request("search");
  }

  async function skip() {
    if (pending.value) return;
    index.value++;
    if (path.value) await request("search");
    else close();
  }

  function fail(err: unknown) {
    error.value = tServer(err instanceof Error ? err.message : String(err));
    loading.value = false;
  }

  async function status(version: number, id: string) {
    try {
      const state = await getScrapeCandidates(id);
      if (version !== selectionVersion || id !== session) return;
      if (state.session !== id || state.path !== path.value) throw new Error(t("The preview no longer matches this recording."));
      preview.value = state;
      if (state.running) {
        timer = setTimeout(() => void status(version, id), 1000);
      } else {
        loading.value = false;
        const suggested = state.suggested_id
          ? state.candidates.find(row => row.id === state.suggested_id && row.kind !== "series") ?? null
          : null;
        if (suggested) {
          suggestion.value = suggested;
          choose(suggested);
        }
        if (state.error || state.stage === "error") error.value = tServer(state.error) || t("Search failed.");
      }
    } catch (err) {
      if (version === selectionVersion) fail(err);
    }
  }

  async function request(op: ScrapeCandidateRequest["op"]) {
    if (!path.value || pending.value || (op !== "search" && !idle.value)) return;
    if (op === "search") reset();
    const recording = path.value;
    let body: ScrapeCandidateRequest;
    if (op === "episodes") {
      if (!series.value || season.value === null) return;
      body = { op, path: recording, session, series_id: series.value.id, season: season.value };
      suggestion.value = null;
      clear();
    } else if (op === "suggest") {
      if (!series.value) return;
      body = { op, path: recording, session, series_id: series.value.id };
      clear();
    } else if (op === "search") body = { op, path: recording };
    else body = { op, path: recording, session };
    if (op === "titles") {
      series.value = null;
      season.value = null;
      suggestion.value = null;
      clear();
    }
    loading.value = true;
    const version = ++selectionVersion;
    try {
      const { session: id } = await requestScrapeCandidates(body);
      if (version !== selectionVersion) {
        if (op === "search") discard(id);
        return;
      }
      if (op !== "search" && session !== id) throw new Error(t("The preview no longer matches this recording."));
      session = id;
      await status(version, id);
    } catch (err) {
      if (version === selectionVersion) fail(err);
    }
  }

  async function select(row: ScrapeCandidate): Promise<void> {
    if (row.kind !== "series") {
      suggestion.value = null;
      if (row.kind === "movie") {
        series.value = null;
        season.value = null;
      }
      choose(row);
      return;
    }
    if (!idle.value) return;
    series.value = row;
    season.value = null;
    suggestion.value = null;
    clear();
    await request("suggest");
  }

  async function episodes(number: number) {
    const show = series.value ?? selectedRow.value;
    if (!idle.value || show?.kind !== "series" || !show.seasons.includes(number)) return;
    series.value = show;
    season.value = number;
    suggestion.value = null;
    await request("episodes");
  }

  async function apply() {
    if (!confirming.value || !canApply.value || !path.value || !selectedRow.value) return;
    confirming.value = false;
    // Correlate even if the POST reaches the server but its response is lost.
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
    pending.value = { id, path: path.value };
    starting.value = true;
    try {
      await startManualScrape(path.value, session, selectedRow.value.id, id);
      session = "";
    } catch (err) {
      if (err instanceof HttpRequestError && err.status && err.status < 500) {
        pending.value = null;
        fail(err);
        return;
      }
      error.value = t("Connection lost. Checking the job status without submitting again.");
    } finally {
      starting.value = false;
    }
    poll();
  }

  async function finish(job: Result) {
    const task = pending.value;
    if (!task) return;
    const result = job.results[0];
    if (job.job_id !== task.id || (result && result.path !== task.path)) {
      error.value = t("Cannot verify this job. Check the recording before trying again.");
    } else if (!job.ok || !result?.ok) {
      error.value = tServer(job.error || result?.error) || t("The NFO could not be saved.");
    } else {
      session = "";
      await applied(task.path, job.error);
      pending.value = null;
      await skip();
      return;
    }
    pending.value = null;
    if (!path.value && session) {
      discard(session);
      session = "";
    }
  }

  return reactive({
    open, close, skip, request, episodes, select, apply, finish, path, index, total: computed(() => queue.value.length),
    rows, selectedKey, selectedRow, series, season, suggestion, preview, error, loading, confirming, pending,
    starting, idle, canApply, kinds, source, columns,
  });
}
