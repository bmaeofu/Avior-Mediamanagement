import { describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import { compareSortValues, useTableSort, type SortColumnSpec } from "./useTableSort";

interface SampleRow {
  id: string;
  name: string;
  year: number | null;
  errors: number | undefined;
  watched: boolean;
  recordedAt: Date | null;
  episode?: string;
}

describe("compareSortValues", () => {
  it("sorts numbers numerically rather than lexicographically", () => {
    expect(compareSortValues(2, 10, false)).toBeLessThan(0);
    expect(compareSortValues(10, 2, false)).toBeGreaterThan(0);
    expect(compareSortValues(2, 10, true)).toBeGreaterThan(0);
  });

  it("sorts strings case-insensitively", () => {
    expect(compareSortValues("alpha", "Beta", false)).toBeLessThan(0);
    expect(compareSortValues("Alpha", "alpha", false)).toBe(0);
    expect(compareSortValues("Beta", "alpha", true)).toBeLessThan(0);
  });

  it("sorts missing values last in both ascending and descending order", () => {
    for (const missing of [null, undefined, "", "   ", Number.NaN]) {
      expect(compareSortValues(missing, "a", false)).toBeGreaterThan(0);
      expect(compareSortValues("a", missing, false)).toBeLessThan(0);
      expect(compareSortValues(missing, "a", true)).toBeGreaterThan(0);
      expect(compareSortValues("a", missing, true)).toBeLessThan(0);
      expect(compareSortValues(missing, null, false)).toBe(0);
    }
  });

  it("sorts booleans and dates accurately", () => {
    expect(compareSortValues(false, true, false)).toBeLessThan(0);
    expect(compareSortValues(false, true, true)).toBeGreaterThan(0);
    const early = new Date("2025-01-01T10:00:00Z");
    const late = new Date("2026-01-01T10:00:00Z");
    expect(compareSortValues(early, late, false)).toBeLessThan(0);
    expect(compareSortValues(early, late, true)).toBeGreaterThan(0);
  });

  it("sorts composite values lexicographically with missing values last", () => {
    expect(compareSortValues([1, 2], [1, 10], false)).toBeLessThan(0);
    expect(compareSortValues([1, 2], [2, 1], false)).toBeLessThan(0);
    expect(compareSortValues([1, null], [1, 2], false)).toBeGreaterThan(0);
    expect(compareSortValues([1, null], [1, 2], true)).toBeGreaterThan(0);
  });
});

describe("useTableSort", () => {
  const sampleRows = ref<SampleRow[]>([
    { id: "1", name: "zebra", year: 2020, errors: 12, watched: true, recordedAt: new Date("2026-03-01Z"), episode: "E03" },
    { id: "2", name: "Alpha", year: null, errors: 2, watched: false, recordedAt: null, episode: "E01" },
    { id: "3", name: "beta", year: 1999, errors: undefined, watched: true, recordedAt: new Date("2025-06-15Z"), episode: "E02" },
    { id: "4", name: "delta", year: 2024, errors: 0, watched: false, recordedAt: new Date("2026-01-10Z"), episode: "E04" },
  ]);

  const columns: SortColumnSpec<SampleRow>[] = [
    { key: "name", sortBy: (r) => r.name },
    { key: "year", sortBy: (r) => r.year },
    { key: "errors", sortBy: (r) => r.errors },
    { key: "watched", sortBy: (r) => r.watched },
    { key: "recordedAt", sortBy: (r) => r.recordedAt },
    { key: "episode", sortBy: (r) => r.episode },
  ];

  it("sorts text case-insensitively in both directions", () => {
    const sorter = useTableSort(sampleRows, { columns, initialKey: "name" });
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual(["2", "3", "4", "1"]);
    sorter.toggleSort("name");
    expect(sorter.sortDesc.value).toBe(true);
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual(["1", "4", "3", "2"]);
  });

  it("sorts numbers numerically with missing values last in both directions", () => {
    const sorter = useTableSort(sampleRows, { columns, initialKey: "year" });
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual(["3", "1", "4", "2"]);
    sorter.toggleSort("year");
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual(["4", "1", "3", "2"]);

    sorter.toggleSort("errors");
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual(["4", "2", "1", "3"]);
    sorter.toggleSort("errors");
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual(["1", "2", "4", "3"]);
  });

  it("sorts a season column by season and then episode in season", () => {
    const rows = ref([
      { id: "s1e2", season: 1, episode: 2 },
      { id: "s2e1", season: 2, episode: 1 },
      { id: "s1e1", season: 1, episode: 1 },
      { id: "s1missing", season: 1, episode: null },
      { id: "none", season: null, episode: null },
    ]);
    const sorter = useTableSort(rows, {
      columns: [
        {
          key: "season",
          sortBy: (row) =>
            row.season == null ? null : [row.season, row.episode],
        },
      ],
      initialKey: "season",
    });
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual([
      "s1e1",
      "s1e2",
      "s1missing",
      "s2e1",
      "none",
    ]);
    sorter.toggleSort("season");
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual([
      "s2e1",
      "s1e2",
      "s1e1",
      "s1missing",
      "none",
    ]);
  });

  it("keeps independent sort state per table instance", () => {
    const tableA = useTableSort(sampleRows, { columns, initialKey: "name" });
    const tableB = useTableSort(sampleRows, { columns, initialKey: "year" });
    tableA.toggleSort("name");
    expect(tableA.sortKey.value).toBe("name");
    expect(tableA.sortDesc.value).toBe(true);
    expect(tableB.sortKey.value).toBe("year");
    expect(tableB.sortDesc.value).toBe(false);
  });

  it("supports multi-mode column cycling", () => {
    const cycleCols: SortColumnSpec<SampleRow>[] = [
      { key: "name", sortBy: (r) => r.name, cycleKeys: ["name", "episode"] },
      { key: "episode", sortBy: (r) => r.episode },
    ];
    const sorter = useTableSort(sampleRows, { columns: cycleCols, initialKey: "name" });
    expect(sorter.sortKey.value).toBe("name");
    expect(sorter.sortDesc.value).toBe(false);

    sorter.toggleSort("name");
    expect(sorter.sortKey.value).toBe("name");
    expect(sorter.sortDesc.value).toBe(true);

    sorter.toggleSort("name");
    expect(sorter.sortKey.value).toBe("episode");
    expect(sorter.sortDesc.value).toBe(false);

    sorter.toggleSort("name");
    expect(sorter.sortKey.value).toBe("episode");
    expect(sorter.sortDesc.value).toBe(true);

    sorter.toggleSort("name");
    expect(sorter.sortKey.value).toBe("name");
    expect(sorter.sortDesc.value).toBe(false);
  });

  it("supports controlled server-side sort without reordering locally", () => {
    const extKey = ref("year");
    const extDesc = ref(true);
    const onSortChange = vi.fn((key: string, desc: boolean) => {
      extKey.value = key;
      extDesc.value = desc;
    });
    const sorter = useTableSort(sampleRows, {
      columns,
      serverSort: true,
      controlledKey: extKey,
      controlledDesc: extDesc,
      onSortChange,
    });
    // Preserves input order when serverSort is true.
    expect(sorter.sortedRows.value.map((r) => r.id)).toEqual(["1", "2", "3", "4"]);
    sorter.toggleSort("year");
    expect(onSortChange).toHaveBeenCalledWith("year", false);
    expect(sorter.sortDesc.value).toBe(false);
  });
});
