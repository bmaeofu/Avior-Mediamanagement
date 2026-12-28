<script setup lang="ts">
import { computed, ref } from "vue";
import searchGuideEn from "../../../docs/search.md?raw";
import { locale, t } from "../i18n";
import { searchGuideDe } from "../i18n/searchGuide.de";

const open = ref(false);
const searchGuide = computed(() => (locale.value === "de" ? searchGuideDe : searchGuideEn));
</script>
<template>
  <span class="search-help-wrap">
    <v-dialog v-model="open" max-width="860" scrollable>
      <template #activator="{ props }">
        <v-btn
          v-bind="props"
          icon="mdi-help-circle-outline"
          variant="text"
          size="small"
          class="search-help-btn"
          :title="t('Search syntax')"
          :aria-label="t('Search syntax')"
        />
      </template>
      <v-card class="search-help-dialog">
        <div class="search-help-header">
          <v-card-title class="search-help-title">{{ t("Search syntax") }}</v-card-title>
          <span class="kbd">?</span>
        </div>
        <v-card-text class="help-document">
          <pre class="help-code">{{ searchGuide }}</pre>
        </v-card-text>
        <v-card-actions class="search-help-actions">
          <v-spacer />
          <v-btn variant="tonal" size="small" @click="open = false">{{ t("Close") }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </span>
</template>

<style scoped>
.search-help-wrap {
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
}

.search-help-btn {
  color: var(--text-muted);
}

.search-help-btn:hover {
  color: var(--text-primary);
}

.search-help-dialog {
  max-height: 85vh;
  padding: 16px 20px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  box-shadow: var(--shadow-sheet);
}

.search-help-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border-subtle);
}

.search-help-title {
  padding: 0;
  font-size: var(--text-md);
  font-weight: 650;
  letter-spacing: -0.015em;
  color: var(--text-primary);
}

.help-document {
  padding: 14px 0;
}

.help-code {
  margin: 0;
  padding: 14px 16px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-code);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.search-help-actions {
  padding: 12px 0 0;
  border-top: 1px solid var(--border-subtle);
}
</style>
