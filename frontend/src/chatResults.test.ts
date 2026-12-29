import { describe, expect, it } from "vitest";
import { appendPage, canLoadMore, resultGroups } from "./chatResults";
import { useTableSort } from "./composables/useTableSort";
import type { ChatToolCall } from "./types";

function call(name: string, data: object): ChatToolCall {
  return { name, ok: true, arguments: {}, result: JSON.stringify(data) };
}

const episode = { title: "Betrogen", play: [{ name: "desktop", url: "dvbplay://betrogen" }] };
const newer = { title: "Der Neue", play: [{ name: "desktop", url: "dvbplay://neue" }] };

describe("chat result tables", () => {
  it("retains the IMDb votes column for unknown counts and distinguishes zero", () => {
    const [group] = resultGroups([call("query", {
      rows: [{name: "A", imdb_votes: null}, {name: "B", imdb_votes: 0}, {name: "C", imdb_votes: 7191}],
    })], "admin");
    expect(group.rows.map(row => row.fields.imdb_votes)).toEqual([null, 0, 7191]);
  });

  it("shows a single guide list with dates and playback only for local copies", () => {
    const groups = resultGroups([call("series_episodes", {
      order: "first_aired", total: 2, rows: [
        { episode: "New", first_aired: "2026-12-27", number: 1352, in_library: false },
        { episode: "Owned", first_aired: "2026-12-18", number: 1350, in_library: true, path: "/media/Owned.mkv" },
      ],
    })], "admin");
    expect(groups).toHaveLength(1);
    expect(groups[0].rows[0].fields).toEqual({ first_aired: "2026-12-27", number: 1352, in_library: false });
    expect(groups[0].rows[0].path).toBeUndefined();
    expect(groups[0].rows[1].path).toBe("/media/Owned.mkv");
  });

  it("pages from the archived slice, preserving original call indices, sort and selection", () => {
    const [group] = resultGroups([
      { name: "lookup", arguments: {}, ok: false },
      call("library_search", { offset: 4, total: 7, returned: 3, rows: [{ name: "B" }] }),
    ], "admin");
    expect(group.index).toBe(1);
    expect(group.next).toBe(5);
    expect(canLoadMore(group)).toBe(true);
    const selected = group.active;
    appendPage(group, call("library_search", { offset: 5, total: 7, recordings: [{ name: "A" }, { name: "C" }] }));
    const table = useTableSort(() => group.rows, { columns: [{ key: "title" }], initialKey: "title" });
    expect(table.sortedRows.value.map(row => row.title)).toEqual(["A", "B", "C"]);
    expect(group.active).toBe(selected);
    expect(group.active?.title).toBe("B");
    expect(group.rows.map(row => row.ordinal)).toEqual([5, 6, 7]);
    expect(canLoadMore(group)).toBe(false);
  });

  it("retains distinct recorded-date playback targets without counting them twice", () => {
    const groups = resultGroups([call("series_episodes", {
      library_count: 2, rows: [episode], newest_recorded: [newer, episode],
    })], "user_ti");
    expect(groups.flatMap(group => group.rows.map(row => row.play?.[0].url))).toEqual([
      "dvbplay://betrogen", "dvbplay://neue",
    ]);
    expect(groups[0].next).toBe(1);
    appendPage(groups[0], call("series_episodes", { offset: 1, library_count: 2, library: [newer] }));
    expect(groups.flatMap(group => group.rows.map(row => row.title))).toEqual(["Betrogen", "Der Neue"]);
  });

  it("keeps lower bounds explicit, rejects unsafe links and stops on empty pages", () => {
    const [group] = resultGroups([call("mediathek_search", {
      total: 99, total_exact: false, rows: [{ title: "A", url_website: "javascript:alert(1)" }],
    })], "user_ro");
    expect(group.partial).toBe(true);
    expect(group.active?.website).toBeUndefined();
    appendPage(group, call("mediathek_search", { total: 99, offset: 1, rows: [] }));
    expect(canLoadMore(group)).toBe(false);
    expect(group.partial).toBe(true);
  });

  it("offers HTTP playback by path only to authorized accounts and never from unrelated tools", () => {
    const play = call("play_recording", { rows: [{ name: "A", path: "/media/A.mkv" }] });
    expect(resultGroups([play], "user_ro")).toEqual([]);
    const [offer, film] = resultGroups([play, call("film_db_search", {
      rows: [{ ...episode, path: "/media/A.mkv" }],
    })], "user_ti");
    expect(offer.active?.path).toBe("/media/A.mkv");
    expect(film.active?.path).toBeUndefined();
    expect(film.active?.play).toBeUndefined();
  });
});
