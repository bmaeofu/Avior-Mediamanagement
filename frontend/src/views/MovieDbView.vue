<script setup lang="ts">
import { computed } from "vue";
import { useAppState } from "../composables/useAppState";
import { movieDbIframeSrc } from "../composables/useCoreData";
import AiSearch from "../components/AiSearch.vue";
import { t } from "../i18n";

const { core } = useAppState();
const iframeSrc = computed(() => movieDbIframeSrc(core.movieDbSearch.value));
</script>

<template>
  <div class="movie-db-view">
    <AiSearch v-if="core.session.value?.role !== 'user_ro'" view="movie-db" :apply="core.openMovieDbWithFilters" />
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
