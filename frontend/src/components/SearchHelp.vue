<script setup lang="ts">
/// The syntax the search fields share. It sits behind a question mark instead
/// of under the field: the list is long, and the field is short. The full
/// reference is docs/search.md.
import { t } from "../i18n";
</script>

<template>
  <v-menu location="bottom end" offset="6">
    <template #activator="{ props }">
      <v-btn
        v-bind="props"
        icon="mdi-help-circle-outline"
        variant="text"
        size="small"
        :title="t('Search syntax')"
        :aria-label="t('Search syntax')"
      />
    </template>
    <v-card class="info-card">
      <div class="info-text">
        <p>{{ t("Search like Everything. Every word must match, case does not matter.") }}</p>
        <p><code>in aller freundschaft</code> — {{ t("all these words appear") }}</p>
        <p><code>"in aller freundschaft (1150)"</code> — {{ t("quotes keep a phrase together") }}</p>
        <p><code>wilsberg|rosenheim</code> — {{ t("the bar means either") }}</p>
        <p><code>wilsberg !48</code> — {{ t("the exclamation mark excludes") }}</p>
        <p><code>Z*</code>, <code>*Z*</code>, <code>?ebra*</code> — {{ t("wildcards match the whole name: Z* starts with Z; *Z* contains Z; ? is one character") }}</p>
        <p><code>ext:mkv</code>, <code>ext:mp4|mkv</code>, <code>*.mp4</code> — {{ t("file extension only") }}</p>
        <p><code>path:transcoded</code> — {{ t("the path contains the text") }}</p>
        <p><code>path:/media/**/Z*</code> — {{ t("double asterisk can cross path separators") }}</p>
        <p><code>dm:7d</code>, <code>dm:today</code>, <code>dm:2025-08</code> — {{ t("the file changed in that window") }}</p>
        <p class="muted">{{ t("The full list is in docs/search.md.") }}</p>
      </div>
    </v-card>
  </v-menu>
</template>

<style scoped>
.info-card {
  max-width: 520px;
  padding: 10px 13px;
}
.info-text p {
  margin: 0 0 4px;
}
.info-text code {
  font-family: var(--mono, monospace);
  font-size: 12px;
}
.muted {
  color: var(--muted);
}
</style>
