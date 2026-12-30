import { ref } from "vue";
import { describe, expect, it } from "vitest";
import { activeRange, activeValue, setFilters } from "./activeFilters";
import { navGroupsFor, NAV_TABS } from "./useCoreData";
import { sectionFromHash, tabFromHash } from "./useTabRoute";

describe("tab navigation", () => {
  it("reads only known tabs from the address", () => {
    expect(tabFromHash("#timers")).toBe("timers");
    expect(tabFromHash("#nope")).toBeNull();
    expect(tabFromHash("")).toBeNull();
    expect(tabFromHash("#timers/caps")).toBe("timers");
  });

  it("reads only known sub-tabs from the address and falls back to the first", () => {
    const values = ["managed", "external", "caps"];
    expect(sectionFromHash("#timers/caps", values)).toBe("caps");
    expect(sectionFromHash("#timers/nope", values)).toBe("managed");
    expect(sectionFromHash("#timers", values)).toBe("managed");
  });

  it("places every tab in exactly one group and drops empty groups", () => {
    const all = navGroupsFor(NAV_TABS).flatMap((group) => group.tabs.map((tab) => tab.value));
    expect([...all].sort()).toEqual(NAV_TABS.map((tab) => tab.value).sort());
    const readOnly = navGroupsFor(
      NAV_TABS.filter((tab) => ["overview", "chat", "mediathek"].includes(tab.value)),
    );
    expect(readOnly.map((group) => group.value)).toEqual(["overview", "media"]);
  });
});

describe("active filters", () => {
  it("lists set filters and clears them to their empty value", () => {
    const genre = ref<string | null>("Krimi");
    const type = ref("all");
    const from = ref("60");
    const to = ref("");
    let searches = 0;
    const build = () =>
      setFilters([
        activeValue("Genre", genre, { after: () => (searches += 1) }),
        activeValue("Type", type, { empty: "all" }),
        activeRange("Duration", from, to, { unit: "min", more: true }),
      ]);
    expect(build().map((filter) => `${filter.label}: ${filter.text}`)).toEqual([
      "Genre: Krimi",
      "Duration: ≥ 60 min",
    ]);
    build().forEach((filter) => filter.clear());
    expect([genre.value, from.value, searches]).toEqual([null, "", 1]);
    expect(build()).toEqual([]);
  });
});
