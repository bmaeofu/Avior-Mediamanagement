<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useAppState } from "../../composables/useAppState";
import { t, tServer } from "../../i18n";

const { core } = useAppState();

const activePhase = computed(() => {
  const raw = core.status.value?.phase?.trim() ?? "";
  return raw.toLowerCase() === "idle" ? "" : raw;
});

const visible = computed(() => {
  if (core.reconciling.value) return true;
  return core.status.value?.status === "running" && activePhase.value.length > 0;
});

const nowTick = ref(Date.now());
let tickTimer: ReturnType<typeof setInterval> | undefined;

function startTicker(): void {
  if (tickTimer) return;
  nowTick.value = Date.now();
  tickTimer = setInterval(() => {
    nowTick.value = Date.now();
  }, 1_000);
}

function stopTicker(): void {
  if (!tickTimer) return;
  clearInterval(tickTimer);
  tickTimer = undefined;
}

watch(
  visible,
  (running) => {
    if (running) {
      startTicker();
    } else {
      stopTicker();
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  stopTicker();
});

const elapsedLabel = computed(() => {
  const since = core.status.value?.phase_since;
  if (!since) return "";
  const seconds = Math.max(0, (nowTick.value - new Date(since).getTime()) / 1000);
  if (!Number.isFinite(seconds)) return "";
  return seconds < 60 ? `${seconds.toFixed(0)} s` : `${(seconds / 60).toFixed(1)} min`;
});
</script>

<template>
  <div v-if="visible" class="run-band" role="status" aria-live="polite">
    <v-progress-linear indeterminate color="primary" height="3" />
    <div class="run-band-body">
      <span class="run-band-stage">{{ t(activePhase || "starting") }}</span>
      <span v-if="core.status.value?.phase_detail" class="run-band-detail">
        {{ tServer(core.status.value.phase_detail) }}
      </span>
      <span v-if="elapsedLabel" class="run-band-since">{{ elapsedLabel }}</span>
    </div>
  </div>
</template>
