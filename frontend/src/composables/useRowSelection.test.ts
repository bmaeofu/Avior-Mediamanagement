import { ref } from "vue";
import { describe, expect, it } from "vitest";
import { useRowSelection } from "./useRowSelection";

interface SampleRow {
  id: string;
  label: string;
}

describe("useRowSelection", () => {
  it("selects and toggles a row by key", () => {
    const rows = ref<SampleRow[]>([
      { id: "a", label: "First" },
      { id: "b", label: "Second" },
    ]);
    const selection = useRowSelection(() => rows.value, (row) => row.id);

    expect(selection.selectedKey.value).toBeNull();
    expect(selection.selectedRow.value).toBeNull();

    selection.toggle(rows.value[0]);
    expect(selection.selectedKey.value).toBe("a");
    expect(selection.selectedRow.value).toEqual({ id: "a", label: "First" });

    selection.toggle(rows.value[1]);
    expect(selection.selectedKey.value).toBe("b");
    expect(selection.selectedRow.value).toEqual({ id: "b", label: "Second" });

    selection.toggle(rows.value[1]);
    expect(selection.selectedKey.value).toBeNull();
    expect(selection.selectedRow.value).toBeNull();
  });

  it("clears the resolved row when the item disappears from the current list", () => {
    const rows = ref<SampleRow[]>([
      { id: "a", label: "First" },
      { id: "b", label: "Second" },
    ]);
    const selection = useRowSelection(() => rows.value, (row) => row.id);

    selection.select(rows.value[0]);
    expect(selection.selectedRow.value?.id).toBe("a");

    rows.value = [{ id: "b", label: "Second" }];
    expect(selection.selectedRow.value).toBeNull();
  });

  it("tracks updated row payloads when the list refreshes with the same key", () => {
    const rows = ref<SampleRow[]>([{ id: "a", label: "Before" }]);
    const selection = useRowSelection(() => rows.value, (row) => row.id);

    selection.select(rows.value[0]);
    rows.value = [{ id: "a", label: "After" }];

    expect(selection.selectedRow.value).toEqual({ id: "a", label: "After" });

    selection.clear();
    expect(selection.selectedKey.value).toBeNull();
    expect(selection.selectedRow.value).toBeNull();
  });
});
