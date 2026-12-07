import { describe, expect, it } from "vitest";
import { commitShort, commitUrl } from "./deploy";

const FULL = "71259b2915fc0e2f1a97984cf7bb0a8fa820a10e";

describe("deploy marker", () => {
  it("shows the seven-character hash GitHub also displays", () => {
    expect(commitShort("71259b2915", FULL)).toBe("71259b2");
  });

  it("links to the exact commit only when the marker is a real commit", () => {
    expect(commitUrl(FULL, "file")).toBe(
      `https://github.com/bmaeofu/Avior-Mediamanagement/commit/${FULL}`,
    );
    expect(commitUrl(FULL, "content")).toBeNull();
  });
});
