import { computed, ref, watch } from "vue";
import { HttpRequestError, previewCron } from "../api";
import { t, tServer } from "../i18n";
import { formatServiceTime } from "../time";
import { TYPING_PAUSE_MS } from "./formatters";

export function useCronPreview(
  expression: () => string | null | undefined,
  timezone: () => string | undefined,
) {
  const nextRun = ref("");
  const validationError = ref("");
  const unavailable = ref(false);
  const cron = computed(() => expression()?.trim() ?? "");

  watch([cron, timezone], ([value, zone], _, onCleanup) => {
    nextRun.value = "";
    validationError.value = "";
    unavailable.value = false;
    if (!value) return;
    if (!zone) {
      validationError.value = "unknown IANA timezone";
      return;
    }

    const controller = new AbortController();
    const refresh = async () => {
      nextRun.value = "";
      try {
        const result = await previewCron(value, zone, controller.signal);
        if (controller.signal.aborted) return;
        nextRun.value = result.next_run;
        // Browser timeouts overflow beyond about 25 days. Recheck the clock
        // without contacting the server until the displayed run has elapsed.
        const due = Date.parse(result.next_run);
        const schedule = () => {
          const remaining = due - Date.now();
          timer = remaining > 2_147_483_647
            ? setTimeout(schedule, 2_147_483_647)
            : setTimeout(refresh, Math.max(1000, remaining));
        };
        schedule();
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof HttpRequestError && error.status === 422) {
          validationError.value = error.message;
        } else {
          unavailable.value = true;
        }
      }
    };
    let timer = setTimeout(refresh, TYPING_PAUSE_MS);
    onCleanup(() => {
      clearTimeout(timer);
      controller.abort();
    });
  }, { immediate: true });

  return computed(() => {
    const error = tServer(validationError.value);
    const zone = timezone();
    let hint = "";
    if (unavailable.value) hint = t("Schedule preview unavailable.");
    else if (nextRun.value && zone) {
      hint = t("Next run: {date} ({zone})", { date: formatServiceTime(nextRun.value, zone), zone });
    } else if (cron.value && !error) hint = t("Checking schedule…");
    return { hint, error };
  });
}
