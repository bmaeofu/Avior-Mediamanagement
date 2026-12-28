<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  DataTable,
  EmptyState,
  PathBadge,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  type DataTableColumn,
} from "../components/ui";
import { dateLocaleTag, formatBytes, formatDuration } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import type { PoolView, ShortRow } from "../composables/useHousekeepingState";
import { t, tServer } from "../i18n";
import type { PoolTask } from "../types";

const { core, housekeeping, dialogs } = useAppState();

const shortColumns = computed<DataTableColumn<ShortRow>[]>(() => [
  {
    key: "name",
    label: t("Name"),
    sortBy: (row) => row.name || row.title || null,
  },
  {
    key: "year",
    label: t("Year"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.year ?? null,
  },
  {
    key: "audio",
    label: t("Audio"),
    nowrap: true,
    sortBy: (row) => row.audio || null,
  },
  {
    key: "errors",
    label: t("Errors"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.errors ?? null,
  },
  {
    key: "size",
    label: t("Size"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.size ?? null,
  },
  {
    key: "planned",
    label: t("Planned"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.planned_seconds ?? null,
  },
  {
    key: "recorded",
    label: t("Recorded"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.recorded_seconds ?? null,
  },
  {
    key: "missing",
    label: t("Missing"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.shortfall_seconds ?? null,
  },
  {
    key: "tolerance",
    label: t("Tolerance"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.tolerance_minutes ?? null,
  },
  {
    key: "verdict",
    label: t("Existing verdict"),
    cellClass: "verdict-cell",
    sortBy: (row) => row.verdict || null,
  },
  {
    key: "library_errors",
    label: t("Ex. ERRORS"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.library_errors ?? null,
  },
]);

const duplicateColumns = computed<DataTableColumn<ShortRow>[]>(() => [
  {
    key: "name",
    label: t("Name"),
    sortBy: (row) => row.name || row.title || null,
  },
  {
    key: "year",
    label: t("Year"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.year ?? null,
  },
  {
    key: "audio",
    label: t("Audio"),
    nowrap: true,
    sortBy: (row) => row.audio || null,
  },
  {
    key: "size",
    label: t("Size"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.size ?? null,
  },
  {
    key: "errors",
    label: t("Errors"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.errors ?? null,
  },
  {
    key: "verdict",
    label: t("Existing verdict"),
    cellClass: "verdict-cell",
    sortBy: (row) => row.verdict || null,
  },
  {
    key: "planned",
    label: t("Planned"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.planned_seconds ?? null,
  },
  {
    key: "missing",
    label: t("Missing"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.shortfall_seconds ?? null,
  },
  {
    key: "tolerance",
    label: t("Tolerance"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.tolerance_minutes ?? null,
  },
]);

function columnsFor(task: PoolTask): DataTableColumn<ShortRow>[] {
  return task.kind === "short" ? shortColumns.value : duplicateColumns.value;
}

function taskHelpText(task: PoolTask): string {
  if (task.kind === "short") {
    return t(
      'The folder name is the module\'s log line: Avior-Go refuses a new recording with "new file too short for replacement" when it ran shorter than its planned runtime by more than the tolerance for that length. Only the slot is compared, never another copy. This card measures each file against the planned duration in its .txt and asks the library separately — whether the film is already there is a second question, and a short recording without a copy stays unique. A file that entered the folder under the old percentage rule may pass this check today, which is why both groups sit in one table.',
    );
  }
  return t(
    "A recording counts as duplicate when the library already holds the name Avior-Go would write for it: title and subtitle through its exclusion lists, prefixes and banners dropped, the release year as the only further distinction. Nothing else is compared.",
  );
}

const activeStemByTask = ref<Record<string, string | null>>({});

watch(
  () => housekeeping.poolReports.value,
  () => {
    activeStemByTask.value = {};
  },
);

function activeStemFor(task: PoolTask): string | null {
  return activeStemByTask.value[housekeeping.poolKey(task)] ?? null;
}

function activeRowFor(task: PoolTask): ShortRow | null {
  const stem = activeStemFor(task);
  if (!stem) return null;
  return housekeeping.taskRows(task).find((row) => row.stem === stem) ?? null;
}

function toggleActiveRow(task: PoolTask, row: ShortRow): void {
  const key = housekeeping.poolKey(task);
  activeStemByTask.value = {
    ...activeStemByTask.value,
    [key]: activeStemByTask.value[key] === row.stem ? null : row.stem,
  };
}

function clearActiveRow(task: PoolTask): void {
  const key = housekeeping.poolKey(task);
  if (activeStemByTask.value[key]) {
    activeStemByTask.value = { ...activeStemByTask.value, [key]: null };
  }
}

function playNewTitle(entry: ShortRow | null): string {
  if (!entry) return t("Select a row first");
  return core.playUrl(entry)
    ? `${t("Play new")}: ${entry.path ?? ""}`
    : t("No playback target is configured");
}

function playExistingTitle(entry: ShortRow | null): string {
  if (!entry) return t("Select a row first");
  if (!entry.library_path?.trim()) return t("The library holds no copy of this recording");
  return core.canPlayExisting(entry)
    ? `${t("Play existing")}: ${entry.library_path}`
    : t("No playback target is configured");
}

function recinfoTitle(task: PoolTask, entry: ShortRow | null): string {
  if (!entry) return t("Select a row first");
  if (!entry.path) return t("Select a row first");
  return task.kind === "short" && entry.library_path
    ? t("Text files and the library copy of {name}", { name: entry.title })
    : t("Text files beside {name}", { name: entry.title });
}

function recinfoExistingTitle(entry: ShortRow | null): string {
  if (!entry) return t("Select a row first");
  return entry.library_path
    ? t("Text files beside the library copy: {path}", { path: entry.library_path })
    : t("The library holds no copy of this recording");
}

function onPlayNew(task: PoolTask): void {
  const entry = activeRowFor(task);
  if (entry && core.playUrl(entry)) core.play(entry);
}

function onPlayExisting(task: PoolTask): void {
  const entry = activeRowFor(task);
  if (entry && core.canPlayExisting(entry)) void core.playLibrary(entry);
}

function onOpenRecinfo(task: PoolTask): void {
  const entry = activeRowFor(task);
  if (entry?.path) openPoolSidecars(task, entry);
}

function onOpenRecinfoExisting(task: PoolTask): void {
  const entry = activeRowFor(task);
  if (entry?.library_path) void dialogs.openSidecars(entry.library_path);
}

function onSelectView(task: PoolTask, value: PoolView | undefined): void {
  if (!value) return;
  clearActiveRow(task);
  housekeeping.setPoolView(task, value);
}

function onToggleRow(task: PoolTask, key: string | number): void {
  housekeeping.togglePoolStem(task, String(key));
}

function onToggleVisible(task: PoolTask, checked: boolean, visibleKeys: (string | number)[]): void {
  const key = housekeeping.poolKey(task);
  const next = new Set(housekeeping.poolSelectionSetFor(task));
  for (const raw of visibleKeys) {
    const stem = String(raw);
    if (checked) next.add(stem);
    else next.delete(stem);
  }
  housekeeping.poolSelection.value = { ...housekeeping.poolSelection.value, [key]: next };
}

function openPoolSidecars(task: PoolTask, entry: ShortRow): void {
  if (!entry.path) return;
  if (task.kind === "short") {
    void dialogs.openSidecars(entry.path, undefined, {
      path: entry.library_path,
      size: entry.library_size,
      minutes: entry.library_duration_minutes,
      resolution: entry.library_resolution,
    });
  } else {
    void dialogs.openSidecars(entry.path);
  }
}

function startPoolMove(task: PoolTask, mode: "move" | "archive"): void {
  housekeeping.poolMoveTask.value = task;
  housekeeping.poolMoveMode.value = mode;
}
</script>

<template>
  <div class="view-stack housekeeping-view">
    <SectionHeader
      :title="t('Maintenance')"
      :help-text="t('Tasks that tidy the recording pools. Nothing is deleted: every match is moved into its archive folder, so a move can be undone by hand. Each configured folder is one task with its own directory.')"
    >
      <template #tabs>
        <slot name="tabs" />
      </template>
      <template #actions>
        <v-btn
          color="primary"
          rounded="pill"
          prepend-icon="mdi-magnify"
          :loading="housekeeping.poolLoading.value"
          @click="housekeeping.scanPools()"
        >
          {{ t("Scan pools") }}
        </v-btn>
      </template>
    </SectionHeader>

    <div v-if="housekeeping.poolError.value || housekeeping.poolMoveResult.value" class="alert-row">
      <v-alert
        v-if="housekeeping.poolError.value"
        type="error"
        variant="tonal"
        density="compact"
      >
        {{ tServer(housekeeping.poolError.value) }}
      </v-alert>

      <v-alert
        v-if="housekeeping.poolMoveResult.value"
        type="success"
        variant="tonal"
        density="compact"
        closable
        @click:close="housekeeping.poolMoveResult.value = null"
      >
        <div>
          {{
            t("Moved {count} recording(s), {size} free.", {
              count: housekeeping.poolMoveResult.value.moved,
              size: formatBytes(housekeeping.poolMoveResult.value.freed),
            })
          }}
        </div>
        <div v-for="line in housekeeping.poolMoveResult.value.skipped" :key="line" class="dt-subtitle">
          {{ line }}
        </div>
      </v-alert>
    </div>

    <v-card v-if="housekeeping.poolScanned.value && !housekeeping.poolReports.value.length" class="content-card">
      <EmptyState
        icon="mdi-broom"
        :message="
          housekeeping.poolConfigured.value
            ? t('The service reported no pool folder.')
            : t('No pool folder configured. Add maintenance.recording_pools to the configuration.')
        "
      />
    </v-card>

    <v-card
      v-for="task in housekeeping.poolReports.value"
      :key="housekeeping.poolKey(task)"
      class="content-card table-card"
    >
      <div class="table-card-header pool-header">
        <div class="pool-header-top">
          <SectionHeader
            :level="3"
            :title="task.source"
            :eyebrow="task.kind === 'short' ? t('Recordings too short in the pool') : t('Duplicate recordings in the pool')"
            :help-text="taskHelpText(task)"
            class="pool-section-header"
          />

          <div v-if="task.ready" class="pool-header-controls">
            <div class="segmented" role="tablist" :aria-label="task.source">
              <button
                type="button"
                role="tab"
                :aria-selected="housekeeping.poolViewFor(task) === 'all'"
                :class="['segmented-btn', { active: housekeeping.poolViewFor(task) === 'all' }]"
                @click="onSelectView(task, 'all')"
              >
                {{ t("{count} recording(s) in the pool", { count: task.recordings ?? 0 }) }}
              </button>
              <button
                v-if="task.kind === 'short'"
                type="button"
                role="tab"
                :aria-selected="housekeeping.poolViewFor(task) === 'short'"
                :class="['segmented-btn', { active: housekeeping.poolViewFor(task) === 'short' }]"
                @click="onSelectView(task, 'short')"
              >
                {{ t("Shorter than planned: {count}", { count: (task.too_short ?? []).length }) }}
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="housekeeping.poolViewFor(task) === 'duplicates'"
                :class="['segmented-btn', { active: housekeeping.poolViewFor(task) === 'duplicates' }]"
                @click="onSelectView(task, 'duplicates')"
              >
                {{ t("Film in the library: {count}", { count: (task.duplicates ?? []).length }) }}
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="housekeeping.poolViewFor(task) === 'unique'"
                :class="['segmented-btn', { active: housekeeping.poolViewFor(task) === 'unique' }]"
                @click="onSelectView(task, 'unique')"
              >
                {{ t("Not in the library: {count}", { count: (task.unique ?? []).length }) }}
              </button>
            </div>

            <v-btn
              variant="text"
              size="small"
              rounded="pill"
              :disabled="!housekeeping.poolRows(task).length"
              @click="housekeeping.toggleAllPool(task)"
            >
              {{
                housekeeping.poolSelectionSetFor(task).size === housekeeping.poolRows(task).length &&
                housekeeping.poolRows(task).length > 0
                  ? t("Select none")
                  : t("Select all")
              }}
            </v-btn>
          </div>
        </div>

        <div class="pool-paths-strip">
          <StatusPill tone="neutral" icon="mdi-database-clock-outline" class="pool-index-pill">
            {{
              t("Library index: {when} · {count} recordings", {
                when: housekeeping.poolLibraryAt.value
                  ? core.formatDate(housekeeping.poolLibraryAt.value)
                  : t("not built"),
                count: housekeeping.poolLibraryMovies.value.toLocaleString(dateLocaleTag()),
              })
            }}
          </StatusPill>
          <PathBadge :label="t('Pool')" :path="task.source || t('not configured')" max-width="min(460px, 100%)" />
          <PathBadge :label="t('Recycle bin')" :path="task.archive || t('not configured')" max-width="min(460px, 100%)" />
          <PathBadge v-if="task.move_target" :label="t('Move to')" :path="task.move_target" max-width="min(460px, 100%)" />
        </div>
      </div>

      <div v-if="task.ready" class="table-card-header pool-actions-bar">
        <p class="table-select-hint">{{ t("Click on row to select") }}</p>
        <div class="table-header-actions">
        <RowActionBtn
          tone="primary"
          icon="mdi-play"
          :disabled="!activeRowFor(task) || !core.playUrl(activeRowFor(task)!)"
          :title="playNewTitle(activeRowFor(task))"
          @click="onPlayNew(task)"
        >
          {{ t("Play new") }}
        </RowActionBtn>
        <RowActionBtn
          tone="neutral"
          icon="mdi-play-box-outline"
          :disabled="!activeRowFor(task) || !core.canPlayExisting(activeRowFor(task)!)"
          :title="playExistingTitle(activeRowFor(task))"
          @click="onPlayExisting(task)"
        >
          {{ t("Play ex.") }}
        </RowActionBtn>
        <RowActionBtn
          tone="neutral"
          icon="mdi-file-document-multiple-outline"
          :disabled="!activeRowFor(task)?.path"
          :title="recinfoTitle(task, activeRowFor(task))"
          @click="onOpenRecinfo(task)"
        >
          {{ t("Files") }}
        </RowActionBtn>
        <RowActionBtn
          tone="neutral"
          icon="mdi-file-document-multiple-outline"
          :disabled="!activeRowFor(task)?.library_path"
          :title="recinfoExistingTitle(activeRowFor(task))"
          @click="onOpenRecinfoExisting(task)"
        >
          {{ t("Files ex.") }}
        </RowActionBtn>
        </div>
      </div>

      <div v-if="task.reason" class="pool-alert-wrap">
        <v-alert type="info" variant="tonal" density="compact">
          {{ tServer(task.reason) }}
        </v-alert>
      </div>

      <template v-if="task.ready">
        <div v-if="housekeeping.poolSelectionSetFor(task).size" class="pool-selection-bar">
          <StatusPill tone="primary">
            {{
              t("{size} will be free.", {
                size: formatBytes(housekeeping.poolSelectedSize(task)),
              })
            }}
          </StatusPill>
          <div class="pool-selection-actions">
            <v-btn
              v-if="task.move_target"
              variant="outlined"
              color="primary"
              size="small"
              rounded="pill"
              prepend-icon="mdi-folder-move-outline"
              :disabled="housekeeping.poolMoving.value"
              @click="startPoolMove(task, 'move')"
            >
              {{
                t("Move {count} to {folder}", {
                  count: housekeeping.poolSelectionSetFor(task).size,
                  folder: housekeeping.moveTargetName(task),
                })
              }}
            </v-btn>
            <v-btn
              variant="outlined"
              color="error"
              size="small"
              rounded="pill"
              prepend-icon="mdi-delete-outline"
              :disabled="housekeeping.poolMoving.value"
              @click="startPoolMove(task, 'archive')"
            >
              {{ t("Move {count} to the recycle bin", { count: housekeeping.poolSelectionSetFor(task).size }) }}
            </v-btn>
          </div>
        </div>

        <DataTable
          :rows="housekeeping.taskRows(task)"
          :columns="columnsFor(task)"
          row-key="stem"
          selectable
          :selected-keys="housekeeping.poolSelectionSetFor(task)"
          row-clickable
          :active-key="activeStemFor(task)"
          paginated
          :default-page-size="50"
          :empty-text="t('No recording matches this view.')"
          @toggle-row="(key) => onToggleRow(task, key)"
          @toggle-all="(checked, visibleKeys) => onToggleVisible(task, checked, visibleKeys)"
          @row-click="(row) => toggleActiveRow(task, row)"
          @update:page="clearActiveRow(task)"
          @update:page-size="clearActiveRow(task)"
        >
          <template #cell-name="{ row }">
            <div class="dt-title">{{ row.name || row.title }}</div>
            <span v-if="task.kind === 'short'" class="dt-subtitle">
              {{ row.channel }} · {{ core.formatDate(row.recorded_at) }}
            </span>
            <span v-else class="dt-subtitle pool-file">{{ row.stem }}</span>
          </template>

          <template #cell-year="{ row }">
            <template v-if="row.year !== null && row.year !== undefined">{{ row.year }}</template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-audio="{ row }">
            <template v-if="row.audio">{{ row.audio }}</template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-size="{ row }">
            <template v-if="row.size">{{ formatBytes(row.size) }}</template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-errors="{ row }">
            <span v-if="row.errors !== null && row.errors !== undefined" :class="{ 'error-count': row.errors > 0 }">{{ row.errors }}</span>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-planned="{ row }">
            <template v-if="row.planned_seconds !== null && row.planned_seconds !== undefined">
              {{ formatDuration(row.planned_seconds) }}
            </template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-recorded="{ row }">
            <template v-if="row.recorded_seconds !== null && row.recorded_seconds !== undefined">
              {{ formatDuration(row.recorded_seconds) }}
            </template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-missing="{ row }">
            <strong v-if="(row.shortfall_seconds ?? 0) > 0" class="text-error">
              {{ formatDuration(row.shortfall_seconds) }}
            </strong>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-tolerance="{ row }">
            <template v-if="row.tolerance_minutes">
              {{ formatDuration(row.tolerance_minutes * 60) }}
            </template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-verdict="{ row }">
            <span v-if="row.verdict" :title="row.verdict">{{ row.verdict }}</span>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-library_errors="{ row }">
            <span v-if="row.library_errors !== null && row.library_errors !== undefined" :class="{ 'error-count': row.library_errors > 0 }">{{ row.library_errors }}</span>
            <span v-else class="dt-empty-val">-</span>
          </template>
        </DataTable>
      </template>
    </v-card>

    <!-- Pool move / recycle confirmation dialog -->
    <v-dialog
      :model-value="housekeeping.poolMoveTask.value !== null"
      max-width="640"
      persistent
      scrollable
      @update:model-value="(value) => { if (!value) housekeeping.poolMoveTask.value = null; }"
    >
      <v-card class="dialog-shell">
        <v-card-title class="dialog-header">
          <span>
            {{
              housekeeping.poolMoveMode.value === "move"
                ? t("Move {count} recording(s) into {folder}?", {
                    count: housekeeping.poolMoveTask.value
                      ? housekeeping.poolSelectionSetFor(housekeeping.poolMoveTask.value).size
                      : 0,
                    folder: housekeeping.poolMoveTask.value
                      ? housekeeping.moveTargetName(housekeeping.poolMoveTask.value)
                      : "",
                  })
                : t("Move {count} recording(s) into the recycle bin?", {
                    count: housekeeping.poolMoveTask.value
                      ? housekeeping.poolSelectionSetFor(housekeeping.poolMoveTask.value).size
                      : 0,
                  })
            }}
          </span>
        </v-card-title>
        <v-card-text class="dialog-body">
          <p class="confirm-copy">
            {{
              housekeeping.poolMoveMode.value === "move"
                ? t("The files leave the pool and land in the configured folder with their logs and text files. Nothing is deleted; a move can be undone by hand.")
                : t("The files leave the pool and land in the recycle bin with their logs and text files. Nothing is deleted; a move can be undone by hand.")
            }}
          </p>
          <div class="move-paths">
            <PathBadge
              v-if="housekeeping.poolMoveTask.value?.source"
              :label="t('Pool')"
              :path="housekeeping.poolMoveTask.value.source"
              max-width="100%"
            />
            <PathBadge
              v-if="
                housekeeping.poolMoveMode.value === 'move'
                  ? housekeeping.poolMoveTask.value?.move_target
                  : housekeeping.poolMoveTask.value?.archive
              "
              :label="housekeeping.poolMoveMode.value === 'move' ? t('Move to') : t('Recycle bin')"
              :path="
                (housekeeping.poolMoveMode.value === 'move'
                  ? housekeeping.poolMoveTask.value?.move_target
                  : housekeeping.poolMoveTask.value?.archive) ?? ''
              "
              max-width="100%"
            />
          </div>
          <p class="muted small-note">
            {{
              t("{size} will be free.", {
                size: formatBytes(
                  housekeeping.poolMoveTask.value
                    ? housekeeping.poolSelectedSize(housekeeping.poolMoveTask.value)
                    : 0,
                ),
              })
            }}
          </p>
        </v-card-text>
        <v-card-actions class="dialog-footer">
          <v-btn
            variant="text"
            rounded="pill"
            :disabled="housekeeping.poolMoving.value"
            @click="housekeeping.poolMoveTask.value = null"
          >
            {{ t("Cancel") }}
          </v-btn>
          <v-spacer />
          <v-btn
            :color="housekeeping.poolMoveMode.value === 'move' ? 'primary' : 'error'"
            variant="flat"
            rounded="pill"
            :loading="housekeeping.poolMoving.value"
            @click="housekeeping.poolMoveTask.value && housekeeping.applyPoolMove(housekeeping.poolMoveTask.value)"
          >
            {{
              housekeeping.poolMoveMode.value === "move"
                ? t("Move to the folder")
                : t("Move to the recycle bin")
            }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
.pool-header.table-card-header {
  position: static;
}

.pool-header {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 12px;
  min-width: 0;
  max-width: 100%;
}

.pool-header-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  min-width: 0;
  max-width: 100%;
}

.pool-section-header {
  margin-bottom: 0;
  min-width: 0;
  max-width: 100%;
}

.pool-header-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
  max-width: 100%;
}

.pool-header-controls .segmented {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  min-width: 0;
  max-width: 100%;
}

.pool-header-controls .segmented-btn {
  max-width: 100%;
  white-space: normal;
  text-align: center;
}

.pool-paths-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  min-width: 0;
  max-width: 100%;
}

.pool-index-pill {
  max-width: 100%;
  white-space: normal;
  border-radius: var(--radius-sm);
}

@media (max-width: 720px) {
  .pool-header-controls {
    width: 100%;
  }

  .pool-header-controls .segmented {
    width: 100%;
    border-radius: 14px;
    padding: 4px;
  }

  .pool-header-controls .segmented-btn {
    flex: 1 1 auto;
    border-radius: 10px;
  }
}

.pool-alert-wrap {
  padding: 12px 22px;
  border-bottom: 1px solid var(--border-subtle);
}

.pool-selection-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 22px;
  background: var(--bg-elevated);
  border-bottom: 1px solid var(--border-subtle);
}

.pool-selection-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.dialog-shell {
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
}

.dialog-header {
  padding: 18px 24px;
  border-bottom: 1px solid var(--border-subtle);
  white-space: normal;
  line-height: 1.35;
}

.dialog-body {
  padding: 18px 24px;
  display: grid;
  gap: 12px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.confirm-copy {
  margin: 0;
  font-size: var(--text-base);
  line-height: 1.5;
  color: var(--text-secondary);
}

.move-paths {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.pool-file {
  font-family: var(--font-mono);
  font-size: var(--text-xs);
}

:deep(.verdict-cell) {
  max-width: 240px;
  white-space: normal;
  overflow-wrap: anywhere;
  font-size: var(--text-sm);
}
</style>
