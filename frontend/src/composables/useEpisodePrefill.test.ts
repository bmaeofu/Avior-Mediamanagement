import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";
import * as api from "../api";
import type { EpisodePrefillStatus } from "../types";
import { useEpisodePrefill } from "./useEpisodePrefill";

vi.mock("../api", () => ({
  getSeriesEpisodesPrefill: vi.fn(),
  startSeriesEpisodesPrefill: vi.fn(),
  cancelSeriesEpisodesPrefill: vi.fn(),
}));

function emptyStatus(overrides: Partial<EpisodePrefillStatus> = {}): EpisodePrefillStatus {
  return {
    running: false,
    phase: null,
    total: 0,
    done: 0,
    applied: 0,
    skipped: 0,
    failed: 0,
    current_series: null,
    current_episode: null,
    error: null,
    started_at: null,
    finished_at: null,
    cancelled: false,
    pending_afterworks: [],
    provider_notices: [],
    ...overrides,
  };
}

async function flush(): Promise<void> {
  await nextTick();
  await Promise.resolve();
  await Promise.resolve();
  await nextTick();
}

function setup(adminInitially = true) {
  const admin = ref(adminInitially);
  const onFinished = vi.fn().mockResolvedValue(undefined);
  const state = useEpisodePrefill({
    isAdmin: () => admin.value,
    onFinished,
  });
  return { admin, onFinished, state };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers();
  vi.mocked(api.getSeriesEpisodesPrefill).mockResolvedValue(emptyStatus());
});

afterEach(() => {
  vi.useRealTimers();
});

describe("useEpisodePrefill", () => {
  it("restores the status for admins, polls an active run and refreshes once at the end", async () => {
    vi.mocked(api.getSeriesEpisodesPrefill)
      .mockResolvedValueOnce(
        emptyStatus({
          running: true,
          phase: "running",
          total: 10,
          done: 4,
          applied: 2,
          skipped: 1,
          failed: 1,
          current_series: "Alpha",
          current_episode: "Folge 3",
          provider_notices: ["OMDb is not configured"],
        }),
      )
      .mockResolvedValueOnce(
        emptyStatus({
          running: false,
          phase: "complete",
          total: 10,
          done: 10,
          applied: 6,
          skipped: 3,
          failed: 1,
          current_series: null,
          current_episode: null,
          finished_at: 20,
          pending_afterworks: [
            { path: "/media/tv/Alpha S01E03.mkv", kind: "marker", error: "conflict", attempts: 1 },
          ],
        }),
      );
    const existing = useEpisodePrefill({ isAdmin: () => false, onFinished: vi.fn() });
    await flush();
    expect(api.getSeriesEpisodesPrefill).not.toHaveBeenCalled();
    expect(existing.canStart.value).toBe(false);
    existing.dispose();

    const { state, onFinished } = setup(true);
    await flush();
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    expect(state.status.value?.running).toBe(true);
    expect(state.progress.value).toBe(40);
    expect(state.hasStatus.value).toBe(true);
    expect(state.canStart.value).toBe(false);
    expect(state.canCancel.value).toBe(true);

    await vi.advanceTimersByTimeAsync(1000);
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(2);
    expect(state.status.value?.phase).toBe("complete");
    expect(state.status.value?.applied).toBe(6);
    expect(state.status.value?.pending_afterworks).toHaveLength(1);
    expect(state.progress.value).toBe(100);
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(state.canStart.value).toBe(true);

    await vi.advanceTimersByTimeAsync(5000);
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(2);
    expect(onFinished).toHaveBeenCalledTimes(1);
    state.dispose();
  });

  it("starts only one job on repeated clicks while running and ignores non-admins", async () => {
    vi.mocked(api.getSeriesEpisodesPrefill).mockResolvedValue(emptyStatus());
    vi.mocked(api.startSeriesEpisodesPrefill).mockResolvedValue(
      emptyStatus({ running: true, phase: "waiting", total: 7 }),
    );

    const nonAdmin = useEpisodePrefill({ isAdmin: () => false, onFinished: vi.fn() });
    await nonAdmin.start();
    expect(api.startSeriesEpisodesPrefill).not.toHaveBeenCalled();
    nonAdmin.dispose();

    const { state } = setup(true);
    await flush();
    await Promise.all([state.start(), state.start()]);
    await flush();
    expect(api.startSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    expect(state.status.value?.running).toBe(true);
    expect(state.status.value?.phase).toBe("waiting");

    await state.start();
    await flush();
    expect(api.startSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    state.dispose();
  });

  it("cancels a running run, keeps waiting for the current episode and refreshes when it ends", async () => {
    vi.mocked(api.getSeriesEpisodesPrefill)
      .mockResolvedValueOnce(emptyStatus({ running: true, phase: "running", total: 4, done: 1 }))
      .mockResolvedValueOnce(emptyStatus({ running: false, phase: "complete", total: 4, done: 2 }));
    vi.mocked(api.cancelSeriesEpisodesPrefill).mockResolvedValue(
      emptyStatus({ running: true, phase: "running", total: 4, done: 1, cancelled: true }),
    );

    const { state, onFinished } = setup(true);
    await flush();
    expect(state.status.value?.running).toBe(true);

    await state.cancel();
    expect(api.cancelSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    expect(state.status.value?.running).toBe(true);
    expect(state.status.value?.cancelled).toBe(true);
    expect(state.cancelRequested.value).toBe(true);
    expect(state.isCancelling.value).toBe(true);
    expect(state.canCancel.value).toBe(false);

    await state.cancel();
    expect(api.cancelSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1000);
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(2);
    expect(state.status.value?.running).toBe(false);
    expect(state.status.value?.phase).toBe("complete");
    expect(onFinished).toHaveBeenCalledTimes(1);
    state.dispose();
  });

  it("cancels immediately while waiting and handles a cancelled-only response", async () => {
    vi.mocked(api.getSeriesEpisodesPrefill)
      .mockResolvedValueOnce(emptyStatus({ running: true, phase: "waiting", total: 3 }))
      .mockResolvedValueOnce(emptyStatus({ running: false, phase: "cancelled", cancelled: true, total: 3 }));
    vi.mocked(api.cancelSeriesEpisodesPrefill).mockResolvedValueOnce({ cancelled: true });

    const { state, onFinished } = setup(true);
    await flush();
    await state.cancel();
    expect(api.cancelSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(2);
    expect(state.cancelRequested.value).toBe(true);
    expect(state.status.value?.phase).toBe("cancelled");
    expect(state.status.value?.cancelled).toBe(true);
    expect(onFinished).toHaveBeenCalledTimes(1);
    state.dispose();
  });

  it("cancels a waiting run directly when DELETE returns the finished status", async () => {
    vi.mocked(api.getSeriesEpisodesPrefill).mockResolvedValue(
      emptyStatus({ running: true, phase: "waiting", total: 3 }),
    );
    vi.mocked(api.cancelSeriesEpisodesPrefill).mockResolvedValue(
      emptyStatus({ running: false, phase: "cancelled", cancelled: true, total: 3 }),
    );

    const { state, onFinished } = setup(true);
    await flush();
    await state.cancel();
    expect(state.status.value?.running).toBe(false);
    expect(state.status.value?.cancelled).toBe(true);
    expect(onFinished).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5000);
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    state.dispose();
  });

  it("stops polling after a failed poll and shows the error", async () => {
    vi.mocked(api.getSeriesEpisodesPrefill)
      .mockResolvedValueOnce(emptyStatus({ running: true, phase: "running", total: 2 }))
      .mockRejectedValueOnce(new Error("Verbindung weg"));

    const { state } = setup(true);
    await flush();
    expect(state.status.value?.running).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(state.error.value).toBe("Verbindung weg");
    expect(state.status.value?.running).toBe(false);
    await vi.advanceTimersByTimeAsync(5000);
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(2);
    state.dispose();
  });

  it("stops polling on dispose so unmounting leaves no timer behind", async () => {
    vi.mocked(api.getSeriesEpisodesPrefill).mockResolvedValue(
      emptyStatus({ running: true, phase: "running", total: 2 }),
    );
    const { state } = setup(true);
    await flush();
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    state.dispose();
    await vi.advanceTimersByTimeAsync(5000);
    expect(api.getSeriesEpisodesPrefill).toHaveBeenCalledTimes(1);
    await state.cancel();
    expect(api.cancelSeriesEpisodesPrefill).not.toHaveBeenCalled();
  });
});
