<script setup lang="ts">
/// Shows a chat answer with its Markdown formatting (see chatMarkdown.ts).
import { computed, h, type FunctionalComponent, type VNodeChild } from "vue";
import { cellSortValue, parseBlocks, parseInline, type Inline } from "../chatMarkdown";
import { DataTable, type DataTableColumn } from "./ui";

const props = defineProps<{ text: string }>();

interface Row {
  id: number;
  cells: string[];
}

function render(parts: Inline[]): VNodeChild[] {
  return parts.map((part) => {
    if (part.type === "text") return part.text;
    if (part.type === "code") return h("code", part.text);
    if (part.type === "link") {
      return h("a", { href: part.href, target: "_blank", rel: "noopener noreferrer" }, render(part.children));
    }
    return h(part.type, render(part.children));
  });
}

const InlineText: FunctionalComponent<{ text: string }> = ({ text }) => render(parseInline(text));
InlineText.props = ["text"];

const blocks = computed(() =>
  parseBlocks(props.text).map((block) => {
    if (block.type !== "table") return block;
    const rows: Row[] = block.rows.map((cells, id) => ({ id, cells }));
    const columns: DataTableColumn<Row>[] = block.header.map((label, index) => {
      const values = block.rows.map((row) => cellSortValue(row[index] ?? "")).filter((value) => value !== "");
      return {
        key: `c${index}`,
        label,
        sortBy: (row) => cellSortValue(row.cells[index] ?? "") || null,
        numeric: values.length > 0 && values.every((value) => typeof value === "number"),
        grow: values.some((value) => String(value).length > 24),
      };
    });
    return { type: "table" as const, columns, rows };
  }),
);
</script>

<template>
  <div class="chat-markdown">
    <template v-for="(block, index) in blocks" :key="index">
      <p v-if="block.type === 'paragraph'"><InlineText :text="block.text" /></p>
      <p v-else-if="block.type === 'heading'" class="chat-markdown__heading"><InlineText :text="block.text" /></p>
      <pre v-else-if="block.type === 'code'">{{ block.text }}</pre>
      <hr v-else-if="block.type === 'rule'" />
      <ul v-else-if="block.type === 'list'">
        <li
          v-for="(item, position) in block.items"
          :key="position"
          :style="{
            marginLeft: `${item.depth * 18}px`,
            listStyleType: item.number === null ? undefined : `'${item.number}. '`,
          }"
        ><InlineText :text="item.text" /></li>
      </ul>
      <DataTable v-else :rows="block.rows" :columns="block.columns" row-key="id" class="chat-markdown__table">
        <template v-for="(column, position) in block.columns" :key="column.key" #[`cell-${column.key}`]="{ row }">
          <InlineText v-if="row.cells[position]" :text="row.cells[position]" />
          <span v-else class="dt-empty-val">-</span>
        </template>
        <template v-for="column in block.columns" :key="column.key" #[`header-${column.key}`]>
          <InlineText :text="column.label" />
        </template>
      </DataTable>
    </template>
  </div>
</template>

<style scoped>
.chat-markdown {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  white-space: normal;
}

.chat-markdown p,
.chat-markdown li {
  margin: 0;
  white-space: pre-line;
}

.chat-markdown__heading {
  font-weight: 650;
}

.chat-markdown ul {
  margin: 0;
  padding-left: 20px;
}

.chat-markdown hr {
  width: 100%;
  border: 0;
  border-top: 1px solid var(--border-default);
}

.chat-markdown a {
  color: var(--accent);
}

.chat-markdown pre {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-code);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.chat-markdown__table {
  overflow: hidden;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}
</style>
