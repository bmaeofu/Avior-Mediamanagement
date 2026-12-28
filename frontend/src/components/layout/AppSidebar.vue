<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useAppState } from "../../composables/useAppState";
import { navGroupsFor } from "../../composables/useCoreData";
import { useSidebar, useSidebarBreakpoint } from "../../composables/useSidebar";
import { t } from "../../i18n";

const { core } = useAppState();
const { collapsed, drawerOpen, isDrawer } = useSidebar();
useSidebarBreakpoint();

const groups = computed(() => navGroupsFor(core.visibleTabs.value));
const rail = computed(() => collapsed.value && !isDrawer.value);
const root = ref<HTMLElement | null>(null);

function openTab(value: string): void {
  core.activeTab.value = value;
  drawerOpen.value = false;
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape" && drawerOpen.value) drawerOpen.value = false;
}

watch(drawerOpen, async (open) => {
  if (!isDrawer.value) return;
  await nextTick();
  const target = open
    ? (root.value?.querySelector<HTMLElement>(".sidebar__item.active") ??
      root.value?.querySelector<HTMLElement>(".sidebar__item"))
    : document.getElementById("sidebar-toggle");
  target?.focus({ preventScroll: true });
});

onMounted(() => window.addEventListener("keydown", onKeydown));
onBeforeUnmount(() => window.removeEventListener("keydown", onKeydown));
</script>

<template>
  <div v-if="isDrawer && drawerOpen" class="sidebar-scrim" @click="drawerOpen = false" />
  <nav
    id="app-sidebar"
    ref="root"
    class="sidebar"
    :class="{
      'sidebar--rail': rail,
      'sidebar--drawer': isDrawer,
      'sidebar--open': drawerOpen,
    }"
    :aria-label="t('Primary navigation')"
  >
    <div v-for="group in groups" :key="group.value" class="sidebar__group">
      <div v-if="group.title" class="sidebar__title">
        <span>{{ t(group.title) }}</span>
      </div>
      <button
        v-for="tab in group.tabs"
        :key="tab.value"
        type="button"
        class="sidebar__item"
        :class="{ active: tab.value === core.activeTab.value }"
        :aria-current="tab.value === core.activeTab.value ? 'page' : undefined"
        :aria-label="t(tab.title)"
        :title="rail ? t(tab.title) : undefined"
        @click="openTab(tab.value)"
      >
        <i :class="['mdi', tab.icon]" aria-hidden="true" />
        <span class="sidebar__label">{{ t(tab.title) }}</span>
      </button>
    </div>
  </nav>
</template>

<style scoped>
.sidebar {
  position: sticky;
  top: var(--app-head-h, 54px);
  flex: 0 0 212px;
  align-self: flex-start;
  width: 212px;
  height: calc(100vh - var(--app-head-h, 54px));
  padding: 10px;
  overflow: hidden auto;
  scrollbar-width: thin;
  background: var(--bg-surface);
  border-right: 1px solid var(--border-subtle);
}

.sidebar--rail {
  flex-basis: 60px;
  width: 60px;
}

.sidebar__title {
  padding: 14px 12px 4px;
  font-size: var(--text-xs);
  line-height: 1.4;
  color: var(--text-muted);
}

.sidebar--rail .sidebar__title {
  height: 1px;
  margin: 8px 6px;
  padding: 0;
  overflow: hidden;
  background: var(--border-subtle);
}

.sidebar__item {
  display: flex;
  align-items: center;
  gap: 11px;
  width: 100%;
  min-height: 36px;
  padding: 0 11px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: var(--text-base);
  font-weight: 500;
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
}

.sidebar__item .mdi {
  flex: none;
  font-size: var(--text-lg);
  line-height: 1;
}

.sidebar__label {
  overflow: hidden;
  text-overflow: ellipsis;
}

.sidebar--rail .sidebar__label {
  display: none;
}

.sidebar__item:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.sidebar__item:focus-visible {
  outline-offset: -2px;
}

.sidebar__item.active {
  background: var(--bg-active);
  color: var(--accent);
  font-weight: 600;
}

.sidebar--drawer {
  position: fixed;
  left: 0;
  bottom: 0;
  z-index: 39;
  align-self: auto;
  width: min(280px, 84vw);
  height: auto;
  visibility: hidden;
  transform: translateX(-100%);
  transition: transform 0.18s ease, visibility 0.18s;
}

.sidebar--drawer.sidebar--open {
  visibility: visible;
  transform: none;
  /* Visible at once, so the focus can move in. */
  transition: transform 0.18s ease;
  box-shadow: var(--shadow-sheet);
}

.sidebar--drawer .sidebar__item {
  min-height: 44px;
}

.sidebar-scrim {
  position: fixed;
  inset: var(--app-head-h, 54px) 0 0;
  z-index: 38;
  background: var(--bg-overlay);
}

@media (prefers-reduced-motion: reduce) {
  .sidebar--drawer,
  .sidebar--drawer.sidebar--open {
    transition: none;
  }
}
</style>
