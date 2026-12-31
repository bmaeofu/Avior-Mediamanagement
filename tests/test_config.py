from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
import yaml

from avior_mediamanagement.config import ConfigError, load_config, next_cron_run


def valid_config() -> dict:
    return {
        "server": {"base_url": "http://dvbms:8089"},
        "media": {"search_paths": ["/media/tv", "/media/transcoded"]},
        "channels": [
            {
                "channel_id": "2359890582722193469",
                "epg_id": "562954315180093",
                "name": "Das Erste HD (AC3,deu)",
            }
        ],
        "film_rules": [
            {
                "id": "example-film",
                "decision": "include",
                "mode": "any",
                "conditions": [
                    {"field": "title", "operator": "contains", "value": "Beispiel"}
                ],
            }
        ],
        "quality": {
            "resolution_min_improvement_percent": 20,
            "audio_accuracy": "medium",
        },
        "timer": {
            "max_open_timers_per_movie": 2,
            "pre_minutes": 2,
            "post_minutes": 2,
            "recording_folder": "Auto",
            "recording_format": 2,
            "reconciliation_interval_seconds": 300,
        },
        "llm": {"enabled": False},
    }


def write_config(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def test_loads_required_timer_and_library_settings(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, valid_config()), environ={})

    assert config.server.base_url == "http://dvbms:8089"
    assert config.media.search_paths == ("/media/tv", "/media/transcoded")
    assert config.channels[0].epg_id == "562954315180093"
    assert config.timer.max_open_timers_per_movie == 2
    assert config.timer.timezone == "Europe/Berlin"
    assert config.avior_go.mongo_url is None
    assert config.avior_go.database == "Avior"
    assert config.avior_go.timeout_seconds == 10
    assert config.film_rules[0].id == "example-film"

def test_avior_mongo_url_is_accepted(tmp_path: Path) -> None:
    data = valid_config()
    data["avior_go"] = {
        "mongo_url": "mongodb://192.168.178.75:27017",
        "database": "Avior",
    }

    config = load_config(write_config(tmp_path, data), environ={})

    assert config.avior_go.mongo_url == "mongodb://192.168.178.75:27017"
    assert config.avior_go.database == "Avior"


def test_non_mongo_avior_url_is_rejected(tmp_path: Path) -> None:
    data = valid_config()
    data["avior_go"] = {"mongo_url": "http://192.168.178.75:27017"}

    with pytest.raises(ConfigError, match="mongodb"):
        load_config(write_config(tmp_path, data), environ={})


def test_empty_avior_database_is_rejected(tmp_path: Path) -> None:
    data = valid_config()
    data["avior_go"] = {"mongo_url": "mongodb://192.168.178.75:27017", "database": ""}

    with pytest.raises(ConfigError, match="database"):
        load_config(write_config(tmp_path, data), environ={})



def test_the_quality_tier_pattern_has_the_expected_default(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, valid_config()), environ={})

    compiled = re.compile(config.media.quality_tier_pattern, re.IGNORECASE)

    assert compiled.sub("", "Film (720p, 5.1)") == "Film"
    assert compiled.sub("", "Film (2024)") == "Film (2024)"
    assert compiled.sub("", "Film (2)") == "Film (2)"


def test_a_custom_quality_tier_pattern_is_accepted(tmp_path: Path) -> None:
    data = valid_config()
    data["media"] = {"search_paths": ["/media/tv"], "quality_tier_pattern": r"\s*\[\d+p\]\s*$"}

    config = load_config(write_config(tmp_path, data), environ={})

    assert config.media.quality_tier_pattern == r"\s*\[\d+p\]\s*$"


@pytest.mark.parametrize("pattern", ["", "   ", "(unclosed"])
def test_a_broken_quality_tier_pattern_is_rejected(tmp_path: Path, pattern: str) -> None:
    data = valid_config()
    data["media"] = {"search_paths": ["/media/tv"], "quality_tier_pattern": pattern}

    with pytest.raises(ConfigError, match="quality_tier_pattern"):
        load_config(write_config(tmp_path, data), environ={})


def test_a_daily_schedule_is_parsed(tmp_path: Path) -> None:
    data = valid_config()
    data["timer"]["schedule_at"] = "22:30"

    config = load_config(write_config(tmp_path, data), environ={})

    assert config.timer.schedule_at is not None
    assert config.timer.schedule_at.hour == 22
    assert config.timer.schedule_at.minute == 30


def test_an_empty_schedule_keeps_the_epg_driven_cycle(tmp_path: Path) -> None:
    data = valid_config()
    data["timer"]["schedule_at"] = ""

    config = load_config(write_config(tmp_path, data), environ={})

    assert config.timer.schedule_at is None


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_blank_crons_preserve_daily_schedule(tmp_path: Path, blank: str | None) -> None:
    data = valid_config()
    data["timer"].update(schedule_at="22:30", reconcile_cron=blank, library_scan_cron=blank)
    timer = load_config(write_config(tmp_path, data), environ={}).timer
    assert timer.schedule_at.isoformat() == "22:30:00"
    assert timer.reconcile_cron is None
    assert timer.library_scan_cron is None


def test_independent_crons_are_loaded(tmp_path: Path) -> None:
    data = valid_config()
    data["timer"].update(reconcile_cron=" 30 4 * * MON-FRI ", library_scan_cron="*/15 * * * *")
    timer = load_config(write_config(tmp_path, data), environ={}).timer
    assert timer.reconcile_cron == "30 4 * * MON-FRI"
    assert timer.library_scan_cron == "*/15 * * * *"


@pytest.mark.parametrize("key", ["reconcile_cron", "library_scan_cron"])
def test_impossible_cron_rejected_on_load(tmp_path: Path, key: str) -> None:
    data = valid_config()
    data["timer"][key] = "0 0 31 FEB *"
    with pytest.raises(ConfigError, match=key):
        load_config(write_config(tmp_path, data), environ={})


@pytest.mark.parametrize(
    "expression,now,expected",
    [
        ("*/15 8,12 * * MON-FRI", "2026-03-27T11:45Z", "2026-03-30T08:00:00+02:00"),
        ("30 2 * * *", "2026-03-29T00:00Z", "2026-03-29T03:00:00+02:00"),
        ("30 2 * * *", "2026-10-25T00:30Z", "2026-10-25T02:30:00+01:00"),
        ("0 0 29 FEB *", "2026-01-01T00:00Z", "2028-02-29T00:00:00+01:00"),
    ],
)
def test_next_cron_run_in_local_time(expression: str, now: str, expected: str) -> None:
    run = next_cron_run(expression, "Europe/Berlin", datetime.fromisoformat(now))
    assert run.isoformat() == expected


@pytest.mark.parametrize(
    "expression",
    [
        "", "@daily", "* * * * * *", "* * * * * * 2027", "60 * * * *", "*/0 * * * *",
        "R * * * *", "H/5 * * * *", "0 0 L * *", "0 0 * * MON#1", "0 0 ? * MON",
        "0 0 31 2 *",
    ],
)
def test_invalid_cron_returns_safe_error(expression: str) -> None:
    with pytest.raises(ValueError, match="cron expression") as error:
        next_cron_run(expression, "UTC", datetime(2026, 1, 1, tzinfo=UTC))
    assert not expression or expression not in str(error.value)


@pytest.mark.parametrize("zone", ["Unknown/NoSuchZone", "../private"])
def test_cron_rejects_bad_timezone_without_echoing_input(zone: str) -> None:
    with pytest.raises(ValueError, match="unknown IANA timezone") as error:
        next_cron_run("* * * * *", zone, datetime(2026, 1, 1, tzinfo=UTC))
    assert zone not in str(error.value)


def test_a_broken_schedule_is_rejected(tmp_path: Path) -> None:
    data = valid_config()
    data["timer"]["schedule_at"] = "22 Uhr"

    with pytest.raises(ConfigError, match="schedule_at"):
        load_config(write_config(tmp_path, data), environ={})


def test_unknown_iana_timezone_is_rejected(tmp_path: Path) -> None:
    data = valid_config()
    data["timer"]["timezone"] = "Unknown/NoSuchZone"

    with pytest.raises(ConfigError, match="unknown IANA timezone"):
        load_config(write_config(tmp_path, data), environ={})


@pytest.mark.parametrize(
    "section,key",
    [
        ("timer", "max_open_timers_per_movie"),
        ("quality", "resolution_min_improvement_percent"),
        ("quality", "audio_accuracy"),
    ],
)
def test_missing_required_policy_fails_closed(
    tmp_path: Path, section: str, key: str
) -> None:
    data = valid_config()
    del data[section][key]

    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, data), environ={})


def test_duplicate_channel_id_is_rejected(tmp_path: Path) -> None:
    data = valid_config()
    data["channels"].append(dict(data["channels"][0], name="duplicate"))

    with pytest.raises(ConfigError, match="duplicate channel"):
        load_config(write_config(tmp_path, data), environ={})


@pytest.mark.parametrize("root", ["/mnt/disk1/media/tv", "/etc", "relative/path"])
def test_search_roots_must_be_under_media_mount(tmp_path: Path, root: str) -> None:
    data = valid_config()
    data["media"]["search_paths"] = [root]

    with pytest.raises(ConfigError, match="/media"):
        load_config(write_config(tmp_path, data), environ={})


def test_empty_film_rules_are_valid_but_produce_no_rule_candidates(tmp_path: Path) -> None:
    data = valid_config()
    data["film_rules"] = []

    config = load_config(write_config(tmp_path, data), environ={})

    assert config.film_rules == ()


def test_episode_pattern_rejects_invalid_regex(tmp_path: Path) -> None:
    data = yaml.safe_load((Path(__file__).parent.parent / "config.example.yaml").read_text(encoding="utf-8"))
    data["series"] = {"episode_patterns": [{"name": "broken", "pattern": "([unclosed"}]}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(ConfigError, match="invalid regular expression"):
        load_config(path)


def test_episode_patterns_must_be_non_empty_and_unique(tmp_path: Path) -> None:
    data = yaml.safe_load((Path(__file__).parent.parent / "config.example.yaml").read_text(encoding="utf-8"))

    data["series"] = {"episode_patterns": []}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError, match="at least one episode pattern"):
        load_config(path)

    data["series"] = {
        "episode_patterns": [
            {"name": "dup", "pattern": r"\(1\)"},
            {"name": "dup", "pattern": r"\(2\)"},
        ]
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError, match="duplicate episode pattern name"):
        load_config(path)


def test_default_episode_patterns_present_without_series_block(tmp_path: Path) -> None:
    data = yaml.safe_load((Path(__file__).parent.parent / "config.example.yaml").read_text(encoding="utf-8"))
    data.pop("series", None)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    config = load_config(path)

    names = [entry.name for entry in config.series.episode_patterns]
    assert names == [
        "sxxexx", "folge-gesamt", "folge", "staffel-folge", "nxn", "folge-textlich",
    ]


def test_metadata_probe_window_is_off_by_default(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, valid_config()))
    assert config.metadata.probe_window.enabled is False
    assert config.metadata.probe_window.start is None
    assert config.metadata.probe_window.end is None


def test_metadata_probe_window_requires_both_times_when_enabled(tmp_path: Path) -> None:
    data = valid_config()
    data["metadata"] = {"probe_window": {"enabled": True, "start": "22:00"}}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError, match="needs start and end"):
        load_config(path)

    data["metadata"]["probe_window"]["end"] = "06:00"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    config = load_config(path)
    assert config.metadata.probe_window.start.strftime("%H:%M") == "22:00"
    assert config.metadata.probe_window.end.strftime("%H:%M") == "06:00"


def test_a_blank_condition_value_is_rejected() -> None:
    """An empty value matches every title, so the rule would include everything."""
    from avior_mediamanagement.config import RuleCondition

    with pytest.raises(Exception):
        RuleCondition.model_validate({"field": "title", "operator": "contains", "value": "   "})


def test_a_broken_regex_condition_is_rejected() -> None:
    from avior_mediamanagement.config import RuleCondition

    with pytest.raises(Exception):
        RuleCondition.model_validate({"field": "title", "operator": "regex", "value": "(?:a|b"})

    assert (
        RuleCondition.model_validate({"field": "title", "operator": "regex", "value": "(?:a|b)"}).value
        == "(?:a|b)"
    )


def test_the_stack_passes_every_environment_variable_the_loader_reads() -> None:
    """Komodo forwards the service location, never individual providers."""
    compose = yaml.safe_load((Path(__file__).resolve().parents[1] / "compose.yaml").read_text(encoding="utf-8"))
    environment = compose["services"]["avior-mediamanagement"]["environment"]

    for name in ("DVBMS_USER", "DVBMS_PASS", "LLM_SERVICE_URL"):
        assert name in environment, f"compose.yaml does not forward {name}"
    assert {name for name in environment if name.startswith(("LLM_", "OLLAMA_"))} == {
        "LLM_SERVICE_URL"
    }


def test_each_platform_gets_its_own_link() -> None:
    from avior_mediamanagement.config import PlaybackConfig

    playback = PlaybackConfig(
        targets=[
            {
                "name": "desktop",
                "template": "dvbplay://{{path}}",
                "path_map": {"/media": "\\\\192.168.178.75\\media"},
            },
            {
                "name": "android",
                "template": "intent://{{path}}#Intent;scheme=smb;type=video/x-matroska;package=org.videolan.vlc;end",
                "path_map": {"/media": "192.168.178.75/media"},
            },
        ]
    )

    links = playback.urls_for("/media/tv/FilmeHD7/Film.mkv")

    assert links == [
        {
            "name": "desktop",
            "url": "dvbplay://\\\\192.168.178.75\\media\\tv\\FilmeHD7\\Film.mkv",
        },
        {
            "name": "android",
            "url": "intent://192.168.178.75/media/tv/FilmeHD7/Film.mkv"
            "#Intent;scheme=smb;type=video/x-matroska;package=org.videolan.vlc;end",
        },
    ]


def test_a_path_outside_the_map_gets_no_link() -> None:
    from avior_mediamanagement.config import PlaybackConfig

    playback = PlaybackConfig(
        targets=[{"template": "dvbplay://{{path}}", "path_map": {"/media": "X"}}]
    )

    assert playback.urls_for("/state/library-index.json") == []
    assert playback.urls_for(None) == []


def test_without_a_target_there_is_no_link() -> None:
    from avior_mediamanagement.config import PlaybackConfig

    assert PlaybackConfig().urls_for("/media/tv/x.mkv") == []


def test_a_windows_share_gets_backslashes_throughout() -> None:
    from avior_mediamanagement.config import PlaybackConfig

    playback = PlaybackConfig(
        targets=[
            {
                "template": "dvbplay://{{path}}",
                "path_map": {"/media": "\\\\server\\media"},
            }
        ]
    )

    assert playback.urls_for("/media/tv/a/b.mkv") == [
        {"name": "desktop", "url": "dvbplay://\\\\server\\media\\tv\\a\\b.mkv"}
    ]


def test_no_llm_service_ignores_stale_yaml_and_provider_environment(tmp_path, monkeypatch) -> None:
    data = valid_config()
    data["llm"] = {"service_url": "http://stale", "enabled": True}
    get = Mock()
    monkeypatch.setattr(httpx, "get", get)
    llm = load_config(write_config(tmp_path, data), {
        "LLM_SERVICE_URL": "  ",
        "LLM_ENABLED": "true",
        "OLLAMA_BASE_URL": "http://legacy",
        "OLLAMA_MODEL": "legacy",
        "LLM_MINIMUM_CONFIDENCE": "0.5",
        "LLM_CHAT_API_KEY": "ignored",
        "LLM_GENRE_PROMPT": "ignored",
    }).llm

    assert not llm.service_url
    assert llm.service_config() == {}
    assert not llm.enabled and llm.minimum_confidence is None
    assert not llm.chat.allow_queries and not llm.genre_prompt
    get.assert_not_called()


@pytest.mark.parametrize("address", ["not-a-url", "http://user:pass@service", "http://service?key=x"])
def test_invalid_or_credentialed_service_address_disables_discovery(tmp_path, address) -> None:
    llm = load_config(write_config(tmp_path, valid_config()), {"LLM_SERVICE_URL": address}).llm
    assert llm.service_url == ""


@pytest.mark.parametrize("value", [-0.01, 1.01])
def test_llm_confidence_range_on_load(tmp_path, value):
    data = valid_config()
    data["llm"] = {"minimum_confidence": value}
    with pytest.raises(ConfigError, match="minimum_confidence"):
        load_config(write_config(tmp_path, data), {})


def test_service_options_are_lazy_and_cached_but_not_serialized(tmp_path, monkeypatch) -> None:
    url = "http://service:8000/proxy/v1/config"
    endpoint = {"id": "chat-0", "api": "openai", "model": "large", "fallback": False}
    decision = {"id": "decision-0", "api": "systemone", "model": "small", "typed": True, "fallback": False}
    get = Mock(return_value=httpx.Response(200, request=httpx.Request("GET", url), json={
        "chat": [{**endpoint, "base_url": "http://provider", "api_key": "private"}],
        "decision": [decision],
        "regex": [endpoint],
        "chat_options": {
            "allow_queries": True, "preference": "fastest", "result_chars": 6500,
            "history_messages": 6, "ready_timeout_seconds": 4, "load_timeout_seconds": 22,
        },
        "enabled": True, "minimum_confidence": 0.75, "genre_prompt": "{genres}: {items}",
    }))
    monkeypatch.setattr(httpx, "get", get)
    data = valid_config()
    data["llm"] = {"minimum_confidence": 0.6, "genre_prompt": "Local: {items}", "api_key": "ignored"}
    config = load_config(write_config(tmp_path, data), {
        "LLM_SERVICE_URL": "  http://service:8000/proxy/// ",
    })
    llm = config.llm
    assert llm.service_url == "http://service:8000/proxy"
    get.assert_not_called()

    assert llm.service_config()["chat"] == [endpoint]
    assert llm == type(llm)(service_url=llm.service_url, minimum_confidence=0.6, genre_prompt="Local: {items}")
    assert llm != llm.model_copy(update={"minimum_confidence": 0.7})
    assert llm != llm.model_copy(update={"genre_prompt": "Changed"})
    assert llm.service_config()["decision"] == [decision]
    assert llm.service_config()["regex"] == [endpoint]
    assert llm.chat.allow_queries and llm.chat.preference == "fastest"
    assert llm.chat.result_chars == 6500 and llm.chat.history_messages == 6
    assert llm.chat.ready_timeout_seconds == 4 and llm.chat.load_timeout_seconds == 22
    assert llm.enabled and llm.minimum_confidence == 0.6
    assert llm.genre_prompt == "Local: {items}"
    assert "minimum_confidence" not in llm.service_config()
    assert "genre_prompt" not in llm.service_config()
    assert "llm" not in config.model_dump(mode="json")
    get.assert_called_once()
    assert get.call_args.args == (url,)
    assert 0 < get.call_args.kwargs["timeout"] <= 5


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("unavailable"),
    httpx.Response(503, request=httpx.Request("GET", "http://service/v1/config")),
    httpx.Response(200, request=httpx.Request("GET", "http://service/v1/config"), text="{"),
    httpx.Response(200, request=httpx.Request("GET", "http://service/v1/config"), json={"chat": 1}),
])
def test_refresh_failure_drops_stale_config_and_recovers(tmp_path, monkeypatch, failure) -> None:
    now = 0.0
    monkeypatch.setattr("avior_mediamanagement.config.monotonic", lambda: now)
    response = httpx.Response(200, request=httpx.Request("GET", "http://service/v1/config"),
                              json={"enabled": True, "minimum_confidence": 0.9})
    get = Mock(side_effect=[response, failure, response])
    monkeypatch.setattr(httpx, "get", get)
    llm = load_config(write_config(tmp_path, valid_config()), {"LLM_SERVICE_URL": "http://service"}).llm

    assert llm.enabled
    now += 60
    assert llm.service_config() == {}
    assert not llm.enabled and llm.minimum_confidence is None
    assert get.call_count == 2
    now += 60
    assert llm.enabled


def test_every_pool_folder_is_one_task_with_its_own_archive(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        """
server:
  base_url: "http://dvbms:8089"
quality:
  resolution_min_improvement_percent: 20
  audio_accuracy: "medium"
timer:
  max_open_timers_per_movie: 2
  pre_minutes: 2
  post_minutes: 2
  recording_folder: "Auto"
  recording_format: 2
  priority: 50
maintenance:
  recording_pools:
    - source: "/recording_pool/a"
      archive: "/recording_pool/a/_archive"
    - source: "/recording_pool/b"
""",
        encoding="utf-8",
    )

    loaded = load_config(config)

    assert [pool.source for pool in loaded.maintenance.recording_pools] == [
        "/recording_pool/a",
        "/recording_pool/b",
    ]
    # Without an archive of its own, a pool moves into a folder beside itself.
    assert loaded.maintenance.pool("/recording_pool/b").archive_path == "/recording_pool/b/_archive"


def test_a_pool_folder_may_not_appear_twice(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        """
server:
  base_url: "http://dvbms:8089"
quality:
  resolution_min_improvement_percent: 20
  audio_accuracy: "medium"
timer:
  max_open_timers_per_movie: 2
  pre_minutes: 2
  post_minutes: 2
  recording_folder: "Auto"
  recording_format: 2
  priority: 50
maintenance:
  recording_pools:
    - source: "/recording_pool/a"
    - source: "/recording_pool/a"
""",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError):
        load_config(config)
