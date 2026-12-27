import { describe, expect, it } from "vitest";
import { movieDbIframeSrc } from "./useCoreData";

describe("movieDbIframeSrc", () => {
  it("opens the plain tab when no film link was used", () => {
    expect(movieDbIframeSrc(null)).toBe("/movie-db/");
  });

  it("encodes the title and keeps the nonce so repeat clicks reload", () => {
    expect(
      movieDbIframeSrc({ query: "Der Pass - Folge 1", nonce: 123 }),
    ).toBe("/movie-db/?q=Der+Pass+-+Folge+1&_=123");
  });

  it("forwards collection filters from a chat answer", () => {
    expect(
      movieDbIframeSrc({
        filters: { schauspieler: "Michael Caine", imdb_min: "7" },
        nonce: 456,
      }),
    ).toBe(
      "/movie-db/?schauspieler=Michael+Caine&imdb_min=7&_=456",
    );
  });
});
