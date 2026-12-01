<script setup lang="ts">
import { ref } from "vue";
import searchGuide from "../../../docs/search.md?raw";
import { t } from "../i18n";

const open = ref(false);
</script>
<template>
  <v-dialog v-model="open" max-width="900" scrollable>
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
    <v-card class="search-help-dialog">
      <v-card-title>{{ t("Search syntax") }}</v-card-title>
      <v-card-text class="help-document"><pre>{{ searchGuide }}</pre></v-card-text>
      <v-card-actions>
        <v-spacer />
        <v-btn variant="text" @click="open = false">{{ t("Close") }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.search-help-dialog {
  max-height: 85vh;
}
.help-document pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: inherit;
  line-height: 1.55;
}
</style>
