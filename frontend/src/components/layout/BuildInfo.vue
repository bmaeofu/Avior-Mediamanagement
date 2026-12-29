<script setup lang="ts">
import { computed } from "vue";
import { useAppState } from "../../composables/useAppState";
import { commitShort, commitUrl } from "../../deploy";
import { t } from "../../i18n";

const { core } = useAppState();
const deployShort = computed(() => commitShort(core.deployHash.value, core.deployFullHash.value));
const deployLink = computed(() => commitUrl(core.deployFullHash.value, core.deploySource.value));
</script>

<template>
  <span v-if="deployShort || core.libraryVersion.value" class="build-pill">
    <span v-if="deployShort" :title="core.deployFullHash.value">
      {{ t("Commit") }}
      <a v-if="deployLink" :href="deployLink" target="_blank" rel="noopener noreferrer">{{ deployShort }}</a>
      <template v-else>{{ deployShort }}</template>
    </span>
    <span v-if="deployShort && core.libraryVersion.value" aria-hidden="true">·</span>
    <span v-if="core.libraryVersion.value" :title="t('Library version')">Shared Library {{ core.libraryVersion.value }}</span>
  </span>
</template>

<style scoped>
.build-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 22px;
  padding: 1px 8px;
  border-radius: var(--radius-pill);
  border: 0.5px solid var(--border-subtle, var(--border));
  background: var(--bg-elevated, var(--surface-subtle));
  color: var(--text-muted, var(--muted));
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  font-variant-numeric: tabular-nums;
  line-height: 1.3;
  white-space: nowrap;
}
a {
  color: inherit;
  text-decoration: none;
  border-bottom: 1px dotted currentColor;
}
a:hover,
a:focus-visible {
  color: var(--accent, currentColor);
}
</style>
