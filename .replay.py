"""Run the reconciliation name comparison against a small, real EPG subset.

One channel set, the configured whitelist and the real library, but only the
events for a few series whose recordings are known to exist. Answers the only
question that matters: does the generated Avior-Go name meet the file on disk?

Uses the live sub_exclude/name_exclude lists, because those determine the
generated name.

Run inside the container:
    docker exec avior-mediamanagement python /state/replay.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

from avior_mediamanagement.avior import AviorMongoRepository
from avior_mediamanagement.avior_filename import build_avior_output_name
from avior_mediamanagement.config import load_config
from avior_mediamanagement.dvbms import DvbmsClient
from avior_mediamanagement.library import name_keys, scan_library, series_episode_title_only
from avior_mediamanagement.rules import canonical_movie_key, event_info_line_and_year

SERIES = ("Morden im Norden", "Hubert ohne Staller", "Die Kanzlei")


async def main() -> int:
    config = load_config("/config/config.yaml")

    db = AviorMongoRepository(
        config.avior_go.mongo_url,
        database=config.avior_go.database,
        timeout_seconds=config.avior_go.timeout_seconds,
    )
    try:
        name_excludes, subtitle_excludes = db.get_filename_exclusions()
    finally:
        db.close()
    print(f"exclusions: {len(name_excludes)} name, {len(subtitle_excludes)} subtitle\n")

    started = time.perf_counter()
    library = scan_library([Path(p) for p in config.media.search_paths])
    print(
        f"library: {len(library.movies)} recordings, {len(library.by_name_key)} keys, "
        f"{time.perf_counter() - started:.1f}s"
    )

    client = DvbmsClient(config.server.base_url)
    try:
        channels = await client.get_channels("HD")
        by_id = {channel.channel_id: channel for channel in channels}
        wanted = [by_id[c.channel_id] for c in config.channels if c.channel_id in by_id]
        events = []
        for channel in wanted:
            events.extend(await client.get_epg(channel))
    finally:
        await client.close()

    print(f"epg: {len(events)} events from {len(wanted)} channels\n")

    subset = [e for e in events if any(s in e.title for s in SERIES)]
    print(f"subset: {len(subset)} events for {', '.join(SERIES)}\n")

    hits = misses = 0
    for event in subset:
        info_line, year = event_info_line_and_year(event)
        generated = build_avior_output_name(
            event.title,
            info_line or "",
            name_excludes=name_excludes,
            subtitle_excludes=subtitle_excludes,
        )
        keys = set(name_keys(generated))
        episode_only = series_episode_title_only(generated)
        if episode_only:
            keys.update(name_keys(episode_only))
        matches = [m for key in keys for m in library.by_name_key.get(key, ())]
        if matches:
            hits += 1
            print(f"  HIT   {generated[:56]:56s} -> {matches[0].path.name[:38]}")
        else:
            misses += 1
            print(f"  MISS  {generated[:56]:56s} | key={canonical_movie_key(event)}")

    print(f"\n{hits} hits, {misses} misses in the subset")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
