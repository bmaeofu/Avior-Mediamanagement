<script setup lang="ts">
import { computed } from "vue";
import { roleLabel } from "../../auth";
import { useAppState } from "../../composables/useAppState";
import { useTheme, type ThemePreference } from "../../composables/useTheme";
import { LOCALES, locale, setLocale, t, type Locale } from "../../i18n";
import { commitShort, commitUrl } from "../../deploy";
import PlaybackTarget from "../PlaybackTarget.vue";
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

function onLocaleChange(value: Locale): void {
  setLocale(value);
}
</script>

<template>
  <header class="app-topbar">
    <div class="app-topbar__inner">
      <div class="header-brand">
        <div class="brand">
          <span class="brand-mark" aria-hidden="true">
            <v-icon icon="mdi-television-play" size="17" />
          </span>
          <div class="brand-copy">
            <span class="brand-name">{{ t("Avior Mediamanagement") }}</span>
            <span
              v-if="core.deployHash.value || core.libraryVersion.value"
              class="build-pill"
              :title="core.deployFullHash.value || `${t('Deploy')} · ${t('Library version')}`"
            >
              <template v-if="core.deployHash.value">{{ t("Commit") }} <a v-if="deployLink" class="build-link" :href="deployLink" target="_blank" rel="noopener noreferrer">{{ deployShort }}</a><template v-else>{{ deployShort }}</template></template>
              <template v-if="core.deployHash.value && core.libraryVersion.value"> · </template>
              <template v-if="core.libraryVersion.value">{{ t("Library") }} {{ core.libraryVersion.value }}</template>
            </span>
          </div>
        </div>
        <span class="divider desktop-only" aria-hidden="true" />
      </div>

      <div class="header-status">
        <StatusPill
          :tone="core.connectionColor.value as StatusTone"
          icon="mdi-lan-connect"
        >
          {{ t("DVBMS {state}", { state: core.connectionLabel.value }) }}
        </StatusPill>
        <StatusPill
          :tone="core.aviorColor.value as StatusTone"
          icon="mdi-database-cog-outline"
        >
          {{ t("Avior DB {state}", { state: core.aviorLabel.value }) }}
        </StatusPill>
        <StatusPill
          :tone="core.statusColor.value as StatusTone"
          icon="mdi-circle-medium"
        >
          {{ t(core.status.value?.status ?? "not-run") }}
        </StatusPill>
        <StatusPill
          :tone="core.cacheColor.value as StatusTone"
          icon="mdi-database-outline"
        >
          {{ core.cacheLabel.value }}
        </StatusPill>
      </div>

      <div class="header-tools">
        <PlaybackTarget
          v-if="core.playTargetNames.value.length > 1"
          v-model="core.playbackTarget.value"
          :targets="core.playTargetNames.value"
        />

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

        <div class="segmented theme-segmented" role="group" :aria-label="t('Appearance')">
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

        <span class="divider desktop-only" aria-hidden="true" />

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
          @click="core.runReconciliation()"
        >
          <i
            class="mdi mdi-sync capsule-btn__icon"
            :class="{ 'is-spinning': core.reconciling.value }"
            aria-hidden="true"
          />
          <span>{{ t("Run full cycle") }}</span>
        </button>

        <template v-if="core.session.value">
          <span class="divider desktop-only" aria-hidden="true" />
          <v-menu location="bottom end" offset="6">
            <template #activator="{ props: menuProps }">
              <button
                type="button"
                class="capsule-btn account-trigger"
                v-bind="menuProps"
                :aria-label="core.session.value.username"
              >
                <i class="mdi mdi-account-circle-outline account-trigger__icon" aria-hidden="true" />
                <span class="account-trigger__name">{{ core.session.value.username }}</span>
                <span class="account-trigger__role">{{ t(roleLabel(core.session.value.role)) }}</span>
                <i class="mdi mdi-chevron-down account-trigger__caret" aria-hidden="true" />
              </button>
            </template>
            <v-list density="compact" min-width="200">
              <v-list-item
                :title="core.session.value.username"
                :subtitle="t(roleLabel(core.session.value.role))"
                prepend-icon="mdi-account-circle-outline"
                :ripple="false"
              />
              <v-divider />
              <v-list-item
                :title="t('Sign out')"
                prepend-icon="mdi-logout"
                @click="core.signOut()"
              />
            </v-list>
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
  max-width: 1520px;
  margin: 0 auto;
  min-height: 54px;
  padding: 6px 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
  flex-wrap: wrap;
}

.header-brand,
.header-status,
.header-tools {
  display: flex;
  align-items: center;
  gap: 8px 10px;
  min-width: 0;
}

.header-brand {
  flex-shrink: 0;
}

.header-status {
  flex: 1 1 auto;
  flex-wrap: wrap;
  gap: 6px;
}

.header-tools {
  flex-shrink: 0;
  flex-wrap: wrap;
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

.divider {
  width: 1px;
  height: 18px;
  background: var(--border-subtle, var(--border));
  flex-shrink: 0;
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

.account-trigger__role {
  color: var(--text-muted, var(--muted));
  font-weight: 400;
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

@media (max-width: 1120px) {
  .desktop-only {
    display: none;
  }
}

@media (max-width: 720px) {
  .app-topbar__inner {
    padding: 8px 14px;
    gap: 8px;
  }

  .header-tools {
    flex-shrink: 1;
    max-width: 100%;
    justify-content: flex-start;
    gap: 6px;
  }

  .build-pill,
  .account-trigger__role {
    display: none;
  }

  .theme-segmented .segmented-btn {
    padding: 3px 8px;
  }
}

@media (max-width: 480px) {
  .app-topbar__inner {
    padding: 8px 14px;
    gap: 6px;
  }

  .brand-name {
    font-size: var(--text-base);
  }

  .segmented-btn {
    padding: 3px 8px;
    font-size: var(--text-xs);
  }

  .capsule-btn {
    min-height: 34px;
    padding: 4px 10px;
  }

  .capsule-btn--icon {
    width: 34px;
  }

  .account-trigger__name {
    max-width: 96px;
  }
}
</style>
