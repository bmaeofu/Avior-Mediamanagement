import { computed, ref, watch } from "vue";
import {
  cancelSeriesEpisodesPrefill,
  getSeriesEpisodesPrefill,
  startSeriesEpisodesPrefill,
} from "../api";
import type { EpisodePrefillStatus } from "../types";
import { errorMessage } from "./formatters";

export const EPISODE_PREFILL_POLL_MS = 1000;

export interface UseEpisodePrefillDeps {
  isAdmin: () => boolean;
  onFinished?: () => void | Promise<void>;
  pollIntervalMs?: number;
}

/**
 * Automatic season/episode NFO assignment: restores the job status for
 * admins, polls while a run is active, starts/cancels runs and triggers the
 * finished callback once per completed run.
 */
export function useEpisodePrefill(deps: UseEpisodePrefillDeps) {
  const status = ref<EpisodePrefillStatus | null>(null);
  const starting = ref(false);
  const cancelling = ref(false);
  const cancelRequested = ref(false);
  const error = ref("");
  const pollInterval = deps.pollIntervalMs ?? EPISODE_PREFILL_POLL_MS;

  let timer: ReturnType<typeof setTimeout> | null = null;
  let generation = 0;
  let disposed = false;
  let observedRunning = false;
  let finishedNotified = false;

  const running = computed(() => status.value?.running ?? false);
  const isCancelling = computed(
    () =>
      cancelling.value ||
      Boolean(
        status.value?.running && (cancelRequested.value || status.value?.cancelled),
      ),
  );
  const canStart = computed(
    () => !disposed && deps.isAdmin() && !starting.value && !running.value,
  );
  const canCancel = computed(
    () =>
      !disposed &&
      deps.isAdmin() &&
      running.value &&
      !cancelling.value &&
      !isCancelling.value,
  );
  const hasStatus = computed(() => {
    const current = status.value;
    if (!current) return Boolean(error.value);
    return Boolean(
      error.value ||
        current.phase != null ||
        current.running ||
        current.done > 0 ||
        current.total > 0 ||
        current.error ||
        (current.pending_afterworks?.length ?? 0) > 0 ||
        (current.provider_notices?.length ?? 0) > 0,
    );
  });
  const progress = computed<number | null>(() => {
    const current = status.value;
    if (!current || !(current.total > 0)) return null;
    return Math.max(0, Math.min(100, Math.round((current.done / current.total) * 100)));
  });

  function stopPolling(): void {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  }

  function schedulePoll(gen: number): void {
    stopPolling();
    timer = setTimeout(() => {
      timer = null;
      void poll(gen);
    }, pollInterval);
  }

  async function notifyFinished(): Promise<void> {
    stopPolling();
    observedRunning = false;
    if (finishedNotified) return;
    finishedNotified = true;
    try {
      await deps.onFinished?.();
    } catch {
      // Refreshing after a finished run is best effort; the status stays visible.
    }
  }

  function applyStatus(next: EpisodePrefillStatus, gen: number): boolean {
    if (disposed || gen !== generation) return false;
    status.value = next;
    if (next.cancelled) cancelRequested.value = true;
    else if (!next.running) cancelRequested.value = false;
    if (next.running) {
      observedRunning = true;
      finishedNotified = false;
    }
    return true;
  }

  async function poll(gen = generation): Promise<void> {
    if (disposed || gen !== generation) return;
    stopPolling();
    try {
      const next = await getSeriesEpisodesPrefill();
      if (!applyStatus(next, gen)) return;
      if (next.running) {
        schedulePoll(gen);
      } else if (observedRunning) {
        await notifyFinished();
      } else {
        stopPolling();
      }
    } catch (err) {
      if (disposed || gen !== generation) return;
      error.value = errorMessage(err);
      if (status.value) status.value = { ...status.value, running: false };
      stopPolling();
    }
  }

  async function restore(): Promise<void> {
    if (disposed || !deps.isAdmin()) return;
    const gen = generation;
    error.value = "";
    try {
      const next = await getSeriesEpisodesPrefill();
      if (!applyStatus(next, gen)) return;
      if (next.running) schedulePoll(gen);
      else stopPolling();
    } catch (err) {
      if (disposed || gen !== generation) return;
      error.value = errorMessage(err);
      stopPolling();
    }
  }

  async function start(): Promise<void> {
    if (
      disposed ||
      !deps.isAdmin() ||
      starting.value ||
      status.value?.running
    ) {
      return;
    }
    starting.value = true;
    error.value = "";
    cancelRequested.value = false;
    observedRunning = false;
    finishedNotified = false;
    const gen = generation;
    try {
      const next = await startSeriesEpisodesPrefill();
      if (!applyStatus(next, gen)) return;
      if (next.running) {
        schedulePoll(gen);
      } else {
        observedRunning = false;
        await notifyFinished();
      }
    } catch (err) {
      if (!disposed && gen === generation) error.value = errorMessage(err);
    } finally {
      starting.value = false;
    }
  }

  async function cancel(): Promise<void> {
    if (
      disposed ||
      !deps.isAdmin() ||
      cancelling.value ||
      cancelRequested.value ||
      !status.value?.running
    ) {
      return;
    }
    cancelling.value = true;
    error.value = "";
    const gen = generation;
    try {
      const result = await cancelSeriesEpisodesPrefill();
      if (disposed || gen !== generation) return;
      if ("running" in result) {
        if (!applyStatus(result, gen)) return;
        if (result.running) {
          cancelRequested.value = true;
          schedulePoll(gen);
        } else {
          cancelRequested.value = Boolean(result.cancelled);
          stopPolling();
          if (observedRunning) await notifyFinished();
        }
      } else if (result.cancelled) {
        cancelRequested.value = true;
        await poll(gen);
      }
    } catch (err) {
      if (!disposed && gen === generation) error.value = errorMessage(err);
    } finally {
      cancelling.value = false;
    }
  }

  watch(
    () => deps.isAdmin(),
    (admin) => {
      if (disposed) return;
      generation += 1;
      stopPolling();
      error.value = "";
      cancelRequested.value = false;
      observedRunning = false;
      finishedNotified = false;
      if (!admin) {
        status.value = null;
        return;
      }
      void restore();
    },
    { immediate: true },
  );

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    generation += 1;
    stopPolling();
  }

  return {
    status,
    starting,
    cancelling,
    cancelRequested,
    error,
    running,
    isCancelling,
    canStart,
    canCancel,
    hasStatus,
    progress,
    restore,
    start,
    cancel,
    dispose,
  };
}
