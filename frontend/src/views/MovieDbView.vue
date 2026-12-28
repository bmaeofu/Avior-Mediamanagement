<script setup lang="ts">
import { computed } from "vue";
import { useAppState } from "../composables/useAppState";
import { movieDbIframeSrc } from "../composables/useCoreData";
import AiSearch from "../components/AiSearch.vue";
import { t } from "../i18n";

const { core } = useAppState();
const iframeSrc = computed(() => movieDbIframeSrc(core.movieDbSearch.value));

// The embedded app accepts arbitrary bounds but its dropdowns only display
// preset intervals. Keep the original bounds visible outside the frame.
const initialBounds = computed(() => {
  const filters = core.movieDbSearch.value?.filters;
  if (!filters) return "";
  const bounds: string[] = [];
  for (const [key, label] of [
    ["imdb", "IMDb"], ["tmdb", "TMDB"], ["rating", t("User rating")],
    ["runtime", t("Duration")],
  ]) {
    const low = filters[`${key}_min`];
    const high = filters[`${key}_max`];
    const unit = key === "runtime" ? " min" : "";
    if (low) bounds.push(`${label} ≥ ${low}${unit}`);
    if (high) bounds.push(`${label} ${key === "runtime" ? "≤" : "<"} ${high}${unit}`);
  }
  return bounds.join(", ");
});
</script>

<template>
  <div class="movie-db-view">
    <AiSearch view="movie-db" :apply="core.openMovieDbWithFilters" />
    <p v-if="initialBounds" class="muted small-note">
      {{ t("Initial filters: {criteria}", { criteria: initialBounds }) }}
    </p>
    <!-- Its own application, its frame keeps its look; it speaks through
         the same origin, so no second login exists, localStorage propagates
         host locale changes live, and player clicks navigate window.top. -->
    <iframe
      class="movie-db-frame"
      :key="core.movieDbSearch.value?.nonce ?? 0"
      :src="iframeSrc"
      :title="t('Film database')"
    />
  </div>
</template>

<style scoped>
.movie-db-view {
  width: 100%;
  min-width: 0;
}

.movie-db-frame {
  width: 100%;
  height: calc(100vh - 150px);
  min-height: 480px;
  border: 0;
  border-radius: var(--radius-md);
  display: block;
}
</style>
