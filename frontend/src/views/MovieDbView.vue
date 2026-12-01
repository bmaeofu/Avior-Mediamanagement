<script setup lang="ts">
import { t } from "../i18n";
</script>

<template>
  <div class="movie-db-view">
    <!-- Its own application, its frame keeps its look; it speaks through
         the same origin, so no second login exists, localStorage propagates
         host locale changes live, and player clicks navigate window.top. -->
    <iframe
      class="movie-db-frame"
      src="/movie-db/"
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
