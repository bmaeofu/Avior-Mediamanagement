import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { effectScope, ref, type EffectScope } from "vue";
import { locale } from "../i18n";
import { useCronPreview } from "./useCronPreview";

const initialLocale = locale.value;
let scope: EffectScope;
const fetchPreview = vi.fn<typeof fetch>();

beforeEach(() => {
  scope = effectScope();
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2030-01-01T00:59:58Z"));
  vi.stubGlobal("fetch", fetchPreview.mockReset());
  locale.value = "de";
});

afterEach(() => {
  scope.stop();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  locale.value = initialLocale;
});

it("refreshes a saved schedule after its displayed run, in the configured timezone", async () => {
  fetchPreview.mockResolvedValueOnce(Response.json({ next_run: "2030-01-01T01:00:00+00:00" }))
    .mockResolvedValueOnce(Response.json({ next_run: "2030-01-01T02:00:00+00:00" }));
  const preview = scope.run(() => useCronPreview(() => "0 * * * *", () => "Asia/Tokyo"))!;
  await vi.advanceTimersByTimeAsync(600);
  expect(preview.value.hint).toContain("10:00");
  await vi.advanceTimersByTimeAsync(2500);
  expect(preview.value.hint).toContain("11:00");
});

it("ignores a late response for the old timezone and clears errors when disabled", async () => {
  const { promise, resolve: finish } = Promise.withResolvers<Response>();
  fetchPreview.mockReturnValueOnce(promise)
    .mockResolvedValueOnce(Response.json({ detail: "unknown IANA timezone" }, { status: 422 }));
  const zone = ref("UTC");
  const cron = ref("0 1 * * *");
  const preview = scope.run(() => useCronPreview(() => cron.value, () => zone.value))!;
  await vi.advanceTimersByTimeAsync(600);
  zone.value = "Invalid";
  await vi.advanceTimersByTimeAsync(600);
  finish(Response.json({ next_run: "2030-01-01T01:00:00+00:00" }));
  await vi.advanceTimersByTimeAsync(0);
  expect(preview.value.error).toContain("Zeitzone");
  cron.value = "   ";
  await vi.advanceTimersByTimeAsync(3000);
  expect(preview.value.error).toBe("");
  expect(preview.value.hint).toBe("");
  expect(fetchPreview).toHaveBeenCalledTimes(2);
});
