<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { roleLabel } from "../../auth";
import { useAppState } from "../../composables/useAppState";
import { useSidebar } from "../../composables/useSidebar";
import { useTheme, type ThemePreference } from "../../composables/useTheme";
import { LOCALES, locale, setLocale, t, type Locale } from "../../i18n";
import { commitShort, commitUrl } from "../../deploy";
import { StatusPill, type StatusTone } from "../ui";

const { core } = useAppState();
const isAdmin = computed(() => core.session.value?.role === "admin");
const deployShort = computed(() => commitShort(core.deployHash.value, core.deployFullHash.value));
const deployLink = computed(() =>
  commitUrl(core.deployFullHash.value, core.deploySource.value),
);
const { preference: themePreference, setPreference: setThemePreference } = useTheme();

const THEME_OPTIONS: { value: ThemePreference; label: string; title: string }[] = [
  { value: "system", label: "Auto", title: "Follow system appearance" },
  { value: "light", label: "Light", title: "Light appearance" },
  { value: "dark", label: "Dark", title: "Dark appearance" },
];

const { collapsed, drawerOpen, isDrawer, toggleSidebar } = useSidebar();
const sidebarOpen = computed(() => (isDrawer.value ? drawerOpen.value : !collapsed.value));

const statusTone = computed(() => core.serviceProblem.value?.tone ?? "success");
const statusText = computed(() => core.serviceProblem.value?.text ?? t("All connected"));
const statusIcon = computed(() =>
  core.serviceProblem.value ? "mdi-alert-circle" : "mdi-check-circle",
);

/// The sidebar and the table action bars stick below the header, so they need
/// its real height.
const header = ref<HTMLElement | null>(null);
let headerObserver: ResizeObserver | undefined;
onMounted(() => {
  headerObserver = new ResizeObserver(() => {
    const height = header.value?.offsetHeight ?? 0;
    if (height) document.documentElement.style.setProperty("--app-head-h", `${height}px`);
  });
  if (header.value) headerObserver.observe(header.value);
});
onBeforeUnmount(() => headerObserver?.disconnect());

function onLocaleChange(value: Locale): void {
  setLocale(value);
}
</script>

<template>
  <header ref="header" class="app-topbar">
    <div class="app-topbar__inner">
      <div class="header-brand">
        <button
          id="sidebar-toggle"
          type="button"
          class="capsule-btn capsule-btn--icon"
          aria-controls="app-sidebar"
          :aria-expanded="sidebarOpen"
          :title="t(sidebarOpen ? 'Collapse navigation' : 'Expand navigation')"
          :aria-label="t(sidebarOpen ? 'Collapse navigation' : 'Expand navigation')"
          @click="toggleSidebar()"
        >
          <i class="mdi mdi-menu capsule-btn__icon" aria-hidden="true" />
        </button>
        <div class="brand">
          <span class="brand-mark" aria-hidden="true">
            <v-icon icon="mdi-television-play" size="17" />
          </span>
          <div class="brand-copy">
            <span class="brand-name">{{ t("Avior Mediamanagement") }}</span>
          </div>
        </div>
      </div>

      <div class="header-tools">
        <v-menu location="bottom end" offset="6" :close-on-content-click="false">
          <template #activator="{ props: menuProps }">
            <button
              type="button"
              class="capsule-btn status-trigger"
              v-bind="menuProps"
              :aria-label="t('Connection status: {state}', { state: statusText })"
            >
              <i
                :class="['mdi', statusIcon, 'capsule-btn__icon', `status-trigger--${statusTone}`]"
                aria-hidden="true"
              />
              <span class="wide-only">{{ statusText }}</span>
              <i class="mdi mdi-chevron-down account-trigger__caret" aria-hidden="true" />
            </button>
          </template>
          <v-card class="header-menu" elevation="0">
            <StatusPill
              wrap
              :tone="core.connectionColor.value as StatusTone"
              icon="mdi-lan-connect"
            >
              {{ t("DVBMS {state}", { state: core.connectionLabel.value }) }}
            </StatusPill>
            <StatusPill
              wrap
              :tone="core.aviorColor.value as StatusTone"
              icon="mdi-database-cog-outline"
            >
              {{ t("Avior DB {state}", { state: core.aviorLabel.value }) }}
            </StatusPill>
            <StatusPill wrap :tone="core.statusColor.value as StatusTone" icon="mdi-sync">
              {{ t("Last reconciliation") }}: {{ t(core.status.value?.status ?? "not-run") }}
            </StatusPill>
            <StatusPill
              wrap
              :tone="core.cacheColor.value as StatusTone"
              icon="mdi-database-outline"
            >
              {{ core.cacheLabel.value }}
            </StatusPill>
          </v-card>
        </v-menu>

        <button
          type="button"
          class="capsule-btn capsule-btn--icon"
          :disabled="core.refreshing.value"
          :title="t('Refresh all data')"
          :aria-label="t('Refresh all data')"
          @click="core.refreshAll()"
        >
          <i
            class="mdi mdi-refresh capsule-btn__icon"
            :class="{ 'is-spinning': core.refreshing.value }"
            aria-hidden="true"
          />
        </button>

        <button
          v-if="isAdmin"
          type="button"
          class="capsule-btn capsule-btn--primary"
          :disabled="core.reconciling.value"
          :title="t('Fetches the EPG, scans the library, applies the rules and writes the timers.')"
          :aria-label="t('Run full cycle')"
          @click="core.runReconciliation()"
        >
          <i
            class="mdi mdi-sync capsule-btn__icon"
            :class="{ 'is-spinning': core.reconciling.value }"
            aria-hidden="true"
          />
          <span class="wide-only">{{ t("Run full cycle") }}</span>
          <span class="phone-only">{{ t("Run") }}</span>
        </button>

        <template v-if="core.session.value">
          <v-menu location="bottom end" offset="6" :close-on-content-click="false">
            <template #activator="{ props: menuProps }">
              <button
                type="button"
                class="capsule-btn account-trigger"
                v-bind="menuProps"
                :aria-label="core.session.value.username"
              >
                <i class="mdi mdi-account-circle-outline account-trigger__icon" aria-hidden="true" />
                <span class="account-trigger__name wide-only">{{ core.session.value.username }}</span>
                <i class="mdi mdi-chevron-down account-trigger__caret" aria-hidden="true" />
              </button>
            </template>
            <v-card class="header-menu" elevation="0">
              <div class="header-menu__account">
                <strong>{{ core.session.value.username }}</strong>
                <span>{{ t(roleLabel(core.session.value.role)) }}</span>
              </div>
              <div class="header-menu__row">
                <span>{{ t("Language") }}</span>
                <div class="segmented" role="group" :aria-label="t('Language')">
                  <button
                    v-for="entry in LOCALES"
                    :key="entry.value"
                    type="button"
                    class="segmented-btn"
                    :class="{ active: locale === entry.value }"
                    :aria-pressed="locale === entry.value"
                    :title="entry.label"
                    @click="onLocaleChange(entry.value)"
                  >
                    {{ entry.short }}
                  </button>
                </div>
              </div>
              <div class="header-menu__row">
                <span>{{ t("Appearance") }}</span>
                <div class="segmented" role="group" :aria-label="t('Appearance')">
                  <button
                    v-for="opt in THEME_OPTIONS"
                    :key="opt.value"
                    type="button"
                    class="segmented-btn"
                    :class="{ active: themePreference === opt.value }"
                    :aria-pressed="themePreference === opt.value"
                    :title="t(opt.title)"
                    @click="setThemePreference(opt.value)"
                  >
                    {{ t(opt.label) }}
                  </button>
                </div>
              </div>
              <div v-if="core.playTargetNames.value.length > 1" class="header-menu__row">
                <span>{{ t("Playback") }}</span>
                <div class="segmented" role="group" :aria-label="t('Playback')">
                  <button
                    v-for="name in core.playTargetNames.value"
                    :key="name"
                    type="button"
                    class="segmented-btn"
                    :class="{ active: core.playbackTarget.value === name }"
                    :aria-pressed="core.playbackTarget.value === name"
                    @click="core.playbackTarget.value = name"
                  >
                    {{ name }}
                  </button>
                </div>
              </div>
              <span
                v-if="core.deployHash.value || core.libraryVersion.value"
                class="build-pill"
                :title="core.deployFullHash.value || `${t('Deploy')} · ${t('Library version')}`"
              >
                <template v-if="core.deployHash.value">{{ t("Commit") }} <a v-if="deployLink" class="build-link" :href="deployLink" target="_blank" rel="noopener noreferrer">{{ deployShort }}</a><template v-else>{{ deployShort }}</template></template>
                <template v-if="core.deployHash.value && core.libraryVersion.value"> · </template>
                <template v-if="core.libraryVersion.value">{{ t("Library") }} {{ core.libraryVersion.value }}</template>
              </span>
              <button type="button" class="capsule-btn" @click="core.signOut()">
                <i class="mdi mdi-logout capsule-btn__icon" aria-hidden="true" />
                {{ t("Sign out") }}
              </button>
            </v-card>
          </v-menu>
        </template>
      </div>
    </div>
  </header>
</template>

<style scoped>
.app-topbar {
  position: sticky;
  top: 0;
  z-index: 40;
  background: var(--bg-toolbar, rgba(255, 255, 255, 0.92));
  backdrop-filter: saturate(150%) blur(14px);
  -webkit-backdrop-filter: saturate(150%) blur(14px);
  border-bottom: 1px solid var(--border-subtle, var(--border));
  flex-shrink: 0;
}

.app-topbar__inner {
  min-height: 54px;
  padding: 6px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
}

.header-brand,
.header-tools {
  display: flex;
  align-items: center;
  gap: 8px 10px;
  min-width: 0;
}

.header-brand {
  flex-shrink: 0;
}

.header-tools {
  flex-shrink: 0;
  justify-content: flex-end;
  gap: 8px;
}

.brand {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  flex-shrink: 0;
}

.brand-mark {
  width: 28px;
  height: 28px;
  border-radius: 8px;
  display: inline-grid;
  place-items: center;
  background: var(--bg-control, var(--surface));
  border: 0.5px solid var(--border-default, var(--border-strong));
  color: var(--accent, var(--brand));
  box-shadow: var(--shadow-thumb, var(--shadow-sm));
  flex-shrink: 0;
}

.brand-copy {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.brand-name {
  font-size: var(--text-md);
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--text-primary, var(--ink));
  white-space: nowrap;
}

.build-pill {
  display: inline-flex;
  align-items: center;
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
.build-link {
  color: inherit;
  text-decoration: none;
  border-bottom: 1px dotted currentColor;
}
.build-link:hover,
.build-link:focus-visible {
  color: var(--accent, currentColor);
}

.segmented {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  border-radius: var(--radius-pill);
  background: var(--bg-elevated, var(--surface-subtle));
  border: 0.5px solid var(--border-subtle, var(--border));
}

.segmented-btn {
  border: 0;
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--text-secondary, var(--ink-secondary));
  font-family: var(--font-sans);
  font-size: var(--text-sm);
  font-weight: 500;
  min-height: 26px;
  padding: 3px 10px;
  line-height: 1.25;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.12s ease, color 0.12s ease, box-shadow 0.12s ease;
}

.segmented-btn:hover:not(.active) {
  color: var(--text-primary, var(--ink));
}

.segmented-btn.active {
  background: var(--bg-control, var(--surface));
  color: var(--text-primary, var(--ink));
  box-shadow: var(--shadow-thumb, var(--shadow-sm));
}

.capsule-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 32px;
  padding: 4px 12px;
  border-radius: var(--radius-pill);
  border: 0.5px solid var(--border-default, var(--border-strong));
  background: var(--bg-control, var(--surface));
  color: var(--text-primary, var(--ink));
  font-family: var(--font-sans);
  font-size: var(--text-sm);
  font-weight: 500;
  line-height: 1.25;
  cursor: pointer;
  white-space: nowrap;
  box-shadow: var(--shadow-thumb, var(--shadow-sm));
  transition: background 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.capsule-btn:hover:not(:disabled) {
  background: var(--bg-hover, var(--surface-hover));
  border-color: var(--border-strong);
}

.capsule-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.capsule-btn--icon {
  width: 32px;
  padding: 0;
  color: var(--text-secondary, var(--ink-secondary));
}

.capsule-btn--primary {
  background: var(--accent, var(--brand));
  border-color: transparent;
  color: var(--text-inverse, #ffffff);
}

.capsule-btn--primary:hover:not(:disabled) {
  background: var(--accent-hover, var(--brand));
  border-color: transparent;
  color: var(--text-inverse, #ffffff);
}

.capsule-btn__icon {
  font-size: var(--text-md);
  line-height: 1;
}

.is-spinning {
  animation: topbar-spin 0.8s linear infinite;
}

@keyframes topbar-spin {
  to {
    transform: rotate(360deg);
  }
}

.account-trigger {
  gap: 6px;
  padding: 4px 11px;
}

.account-trigger__icon {
  font-size: var(--text-md);
  color: var(--accent, var(--brand));
}

.account-trigger__name {
  max-width: 130px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.account-trigger__caret {
  font-size: var(--text-md);
  line-height: 1;
  color: var(--text-muted, var(--muted));
  transition: color 0.12s ease;
}

.account-trigger:hover .account-trigger__caret {
  color: var(--text-primary, var(--ink));
}

.status-trigger--success {
  color: var(--tone-success-fg);
}

.status-trigger--warning {
  color: var(--tone-warning-fg);
}

.status-trigger--error {
  color: var(--tone-error-fg);
}

.header-menu {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
  width: 300px;
  max-width: calc(100vw - 24px);
  padding: 14px;
}

.header-menu__account,
.header-menu__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  font-size: var(--text-sm);
}

.header-menu .build-pill {
  align-self: flex-start;
  white-space: normal;
}

.status-trigger .wide-only {
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.phone-only {
  display: none;
}

@media (max-width: 900px) {
  .wide-only {
    display: none;
  }

  .phone-only {
    display: inline;
  }
}

@media (max-width: 720px) {
  .app-topbar__inner {
    padding: 6px 10px;
    gap: 6px;
  }

  .header-tools {
    gap: 6px;
  }

  .brand-name {
    display: none;
  }

  .capsule-btn {
    min-height: 40px;
  }

  .capsule-btn--icon {
    width: 40px;
  }
}
</style>
