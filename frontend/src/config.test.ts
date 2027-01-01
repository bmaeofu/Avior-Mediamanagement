import { describe, expect, it } from "vitest";
import { reactive } from "vue";
import type { AppConfig } from "./config";
import {
  dumpConfig,
  isValidEpisodePrefillTimeout,
  parseConfigYaml,
  sanitizePublicConfig,
} from "./config";

const publicConfig: AppConfig = {
  server: { base_url: "http://dvbms:8089", username: "alice", authenticated: true },
  avior_go: {
    mongo_url: "mongodb://192.168.178.75:27017",
    database: "Avior",
    timeout_seconds: 10,
  },
  media: { search_paths: ["/media/tv", "/media/transcoded"] },
  channels: [{ channel_id: "101", epg_id: "201", name: "HD One" }],
  film_rules: [{
    id: "feature-films",
    decision: "include",
    mode: "any",
    enabled: true,
    conditions: [{ field: "subtitle", operator: "contains", value: "Spielfilm" }],
  }],
  quality: { resolution_min_improvement_percent: 20, audio_accuracy: "medium" },
  timer: {
    max_open_timers_per_movie: 2,
    pre_minutes: 2,
    post_minutes: 2,
    recording_folder: "Auto",
    recording_format: 2,
    priority: 50,
    after_process: "avior_transcode",
    reconciliation_interval_seconds: 300,
    timezone: "Europe/Berlin",
  },
};

describe("configuration editor helpers", () => {
  it("removes response-only and credential fields before YAML persistence", () => {
    const source = structuredClone({
      ...publicConfig,
      server: { ...publicConfig.server, password: "do-not-save" },
    });

    const safe = sanitizePublicConfig(source);
    const yaml = dumpConfig(source);

    expect(safe.server).not.toHaveProperty("authenticated");
    expect(safe.server).not.toHaveProperty("password");
    expect(yaml).not.toContain("do-not-save");
    expect(yaml).not.toContain("authenticated:");
    expect(parseConfigYaml(yaml).server.base_url).toBe("http://dvbms:8089");
  });

  it("serializes reactive configuration state held by the editor", () => {
    const yaml = dumpConfig(reactive(structuredClone(publicConfig)) as AppConfig);

    expect(yaml).toContain("base_url: http://dvbms:8089");
    expect(parseConfigYaml(yaml).timer.max_open_timers_per_movie).toBe(2);
  });

  it("rejects a YAML document whose root is not a mapping", () => {
    expect(() => parseConfigYaml("- not-a-config\n- still-not-a-config\n")).toThrow(
      "Configuration must be a YAML mapping.",
    );
  });

  it("rejects malformed section shapes before applying YAML to the form", () => {
    expect(() => parseConfigYaml("server: []\nquality: {}\ntimer: {}\n")).toThrow(
      "Configuration section 'server' must be a mapping.",
    );
  });

  it("clears blank cron fields without dropping the legacy full schedule", () => {
    const parsed = parseConfigYaml(`
server: {}
quality: {}
timer:
  schedule_at: ["03:00"]
  reconcile_cron: "  "
  library_scan_cron: " */15 * * * * "
`);
    expect(parseConfigYaml(dumpConfig(parsed)).timer).toMatchObject({
      schedule_at: ["03:00"],
      reconcile_cron: null,
      library_scan_cron: "*/15 * * * *",
    });
  });

  it("rejects non-text schedules before applying YAML to the form", () => {
    expect(() => parseConfigYaml("server: {}\nquality: {}\ntimer: {library_scan_cron: 5}"))
      .toThrow(/library_scan_cron/);
  });

  it("keeps the ffprobe window as quoted times and defaults to off", () => {
    const base = "server: {}\nquality: {}\ntimer: {}\n";
    expect(parseConfigYaml(base).metadata?.probe_window).toEqual({ enabled: false, start: null, end: null });

    const window = "metadata: {probe_window: {enabled: true, start: '19:00', end: '23:59'}}\n";
    const dumped = dumpConfig(parseConfigYaml(base + window));
    // Unquoted, the server's YAML 1.1 parser would read 19:00 as the number 1140.
    expect(dumped).toMatch(/start: ['"]19:00['"]/);
    expect(parseConfigYaml(dumped).metadata?.probe_window).toEqual({ enabled: true, start: "19:00", end: "23:59" });
  });

  it("adds Avior MongoDB defaults when YAML omits them", () => {
    const parsed = parseConfigYaml("server:\n  base_url: http://dvbms:8089\nquality: {}\ntimer: {}\n");

    expect(parsed.avior_go.mongo_url).toBeNull();
    expect(parsed.avior_go.database).toBe("Avior");
    expect(parsed.avior_go.timeout_seconds).toBe(10);
  });
});

describe("episode prefill timeout", () => {
  const base = "server: {}\nquality: {}\ntimer: {}\n";

  it("defaults the per-episode timeout to 60 seconds when the series block omits it", () => {
    const parsed = parseConfigYaml(`${base}series:\n  exclude: [NaturNah]\n`);
    expect(parsed.series?.episode_prefill_timeout_seconds).toBe(60);
    expect(parsed.series?.exclude).toEqual(["NaturNah"]);
    expect(dumpConfig(parsed)).toContain("episode_prefill_timeout_seconds: 60");
  });

  it("accepts the inclusive range 15 to 600 and rejects invalid values", () => {
    for (const value of [15, 60, 600]) {
      expect(isValidEpisodePrefillTimeout(value)).toBe(true);
      const parsed = parseConfigYaml(
        `${base}series:\n  episode_prefill_timeout_seconds: ${value}\n`,
      );
      expect(parsed.series?.episode_prefill_timeout_seconds).toBe(value);
    }
    for (const value of [14, 601, 0, -1, 60.5, Number.NaN, "60"]) {
      expect(isValidEpisodePrefillTimeout(value)).toBe(false);
      const rendered = Number.isNaN(value) ? ".nan" : typeof value === "string" ? `"${value}"` : value;
      expect(() =>
        parseConfigYaml(`${base}series:\n  episode_prefill_timeout_seconds: ${rendered}\n`),
      ).toThrow(/episode_prefill_timeout_seconds.*between 15 and 600/);
    }
  });

  it("does not add a series block when the configuration omits it", () => {
    expect(parseConfigYaml(base).series).toBeUndefined();
  });
});

describe("config round trip", () => {
  it("keeps media keys the form does not edit", () => {
    const source = [
      "server: {base_url: 'http://dvbms:8089'}",
      "media:",
      "  search_paths: [/media/tv]",
      "  series_prefixes: ['terra']",
      "  series_banners: ['42']",
      "series:",
      "  exclude: [NaturNah]",
      "channels: []",
      "film_rules: []",
      "quality: {resolution_min_improvement_percent: 20, audio_accuracy: medium}",
      "timer: {max_open_timers_per_movie: 2, pre_minutes: 2, post_minutes: 2, recording_folder: Auto,",
      "  recording_format: 2, priority: 50, after_process: null, reconciliation_interval_seconds: 300,",
      "  timezone: Europe/Berlin}",
      "llm:",
      "  chat:",
      "    base_url: https://chat.test/v1",
      "    model: secret-model",
      "    api_key: secret-key",
    ].join("\n");

    const dumped = dumpConfig(parseConfigYaml(source));

    // Preserve optional media keys through a GUI save round-trip.
    expect(dumped).toContain("series_prefixes");
    expect(dumped).toContain("series_banners");
    expect(dumped).toContain("exclude");
    // LLM configuration belongs to the environment and is never written back.
    expect(dumped).not.toContain("llm:");
    expect(dumped).not.toContain("secret-model");
    expect(dumped).not.toContain("secret-key");
  });
});
