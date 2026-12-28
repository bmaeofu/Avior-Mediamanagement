from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from avior_mediamanagement.config import ConfigError, load_config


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
    """A stack variable that compose does not list never reaches the container.

    The service reads the model endpoints from its process environment, so the
    compose file must forward them; otherwise the assistant stays "not
    configured" no matter what the operator enters in Komodo.
    """
    compose = yaml.safe_load((Path(__file__).resolve().parents[1] / "compose.yaml").read_text(encoding="utf-8"))
    environment = compose["services"]["avior-mediamanagement"]["environment"]

    for name in (
        "DVBMS_USER",
        "DVBMS_PASS",
        "OLLAMA_BASE_URL",
        "OLLAMA_MODEL",
        "OLLAMA_BASE_URL_FALLBACK",
        "OLLAMA_MODEL_FALLBACK",
    ):
        assert name in environment, f"compose.yaml does not forward {name}"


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


def test_the_stack_environment_sets_the_chat_limits(tmp_path) -> None:
    """Komodo sets these; unused names in the environment are silent traps."""
    import shutil

    from avior_mediamanagement.config import load_config

    config = tmp_path / "config.yaml"
    shutil.copy("config.example.yaml", config)

    loaded = load_config(
        config,
        {
            "LLM_CHAT_BASE_URL": "http://a:11434",
            "LLM_CHAT_MODEL": "qwen3:8b",
            "LLM_CHAT_RESULT_CHARS": "4000",
            "LLM_CHAT_HISTORY_MESSAGES": "12",
            "LLM_CHAT_THINK": "false",
        },
    )

    assert loaded.llm.result_chars == 4000
    assert loaded.llm.history_messages == 12
    assert loaded.llm.chat is not None
    assert loaded.llm.chat.model == "qwen3:8b"
    assert loaded.llm.chat.reasoning == "none"


@pytest.mark.parametrize("prefix", ["LLM_CHAT_", "LLM_DECISION_"])
def test_tuning_options_do_not_create_a_fallback(tmp_path, prefix) -> None:
    config = write_config(tmp_path, valid_config())
    llm = load_config(config, {
        prefix + "BASE_URL": "http://primary:11434",
        prefix + "MODEL": "local",
        prefix + "REASONING_EFFORT": "none",
        prefix + "FALLBACK_SLOW_TIMEOUT_SECONDS": "120",
        "LLM_CHAT_FALLBACK_ALLOW_QUERIES": "false",  # Compose default
    }).llm
    hosts = llm.chat if prefix == "LLM_CHAT_" else llm.decision
    assert hosts is not None
    assert hosts.fallback is None


@pytest.mark.parametrize("prefix", ["LLM_CHAT_", "LLM_DECISION_"])
def test_fallback_inherits_budgets_but_can_enable_ollama_thinking(tmp_path, prefix) -> None:
    config = write_config(tmp_path, valid_config())
    llm = load_config(config, {
        prefix + "BASE_URL": "http://primary:11434",
        prefix + "MODEL": "primary",
        prefix + "REASONING_EFFORT": "none",
        prefix + "TIMEOUT_SECONDS": "14",
        prefix + "SLOW_TIMEOUT_SECONDS": "72",
        prefix + "FALLBACK_BASE_URL": "http://fallback:11434",
        prefix + "FALLBACK_MODEL": "small",
        prefix + "FALLBACK_API": "ollama",
        prefix + "FALLBACK_THINK": "true",
        prefix + "FALLBACK_NUM_CTX": "8192",
    }).llm
    hosts = llm.chat if prefix == "LLM_CHAT_" else llm.decision
    assert hosts is not None and hosts.fallback is not None
    assert hosts.fallback.timeout_seconds == 14
    assert hosts.fallback.slow_timeout_seconds == 72
    assert hosts.fallback.reasoning == "enabled"
    assert hosts.fallback.num_ctx == 8192


def test_decision_fallback_overrides_only_its_own_limits(tmp_path) -> None:
    config = write_config(tmp_path, valid_config())
    decision = load_config(config, {
        "LLM_DECISION_MODEL": "gemini-decision-2",
        "LLM_DECISION_RPM": "12",
        "LLM_DECISION_TPM": "8000",
        "LLM_DECISION_RPD": "90",
        "LLM_DECISION_TIMEOUT_SECONDS": "10",
        "LLM_DECISION_FALLBACK_MODEL": "gemini-decision-1",
        "LLM_DECISION_FALLBACK_TPM": "4000",
    }).llm.decision
    assert decision is not None and decision.fallback is not None
    assert decision.fallback.rpm_limit == 12
    assert decision.fallback.tpm_limit == 4000
    assert decision.fallback.rpd_limit == 90
    assert decision.fallback.timeout_seconds == 10


def test_decision_model_env_overrides_and_fallback(tmp_path) -> None:
    import shutil

    from avior_mediamanagement.config import load_config

    config = tmp_path / "config.yaml"
    shutil.copy("config.example.yaml", config)

    loaded = load_config(
        config,
        {
            "LLM_DECISION_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
            "LLM_DECISION_MODEL": "gemini-decision-2",
            "LLM_DECISION_API": "openai",
            "LLM_DECISION_API_KEY": "test-key",
            "LLM_DECISION_REASONING_EFFORT": "none",
            "LLM_DECISION_FALLBACK_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
            "LLM_DECISION_FALLBACK_MODEL": "gemini-decision-1",
            "LLM_DECISION_FALLBACK_API": "openai",
            "LLM_GENRE_PROMPT": "Custom {genres} :: {items}",
            "LLM_DECISION_RPM": "200",
            "LLM_DECISION_TPM": "50000",
            "LLM_DECISION_RPD": "10000",
            "LLM_DECISION_FALLBACK_RPM": "180",
            "LLM_DECISION_FALLBACK_TPM": "45000",
            "LLM_DECISION_FALLBACK_RPD": "9000",
        },
    )

    assert loaded.llm.decision is not None
    assert loaded.llm.decision.model == "gemini-decision-2"
    assert loaded.llm.decision.api_key == "test-key"
    assert loaded.llm.decision.reasoning == "none"
    assert loaded.llm.decision.rpm_limit == 200
    assert loaded.llm.decision.tpm_limit == 50000
    assert loaded.llm.decision.rpd_limit == 10000
    assert loaded.llm.decision.fallback is not None
    assert loaded.llm.decision.fallback.model == "gemini-decision-1"
    assert loaded.llm.decision.fallback.reasoning == "none"
    assert loaded.llm.decision.fallback.rpm_limit == 180
    assert loaded.llm.decision.fallback.tpm_limit == 45000
    assert loaded.llm.decision.fallback.rpd_limit == 9000
    assert loaded.llm.genre_prompt == "Custom {genres} :: {items}"


def test_decision_model_alone_uses_the_decisions_endpoint(tmp_path) -> None:
    """A Gemini Decision model name selects the Decisions API and its host."""
    import shutil

    from avior_mediamanagement.config import load_config

    config = tmp_path / "config.yaml"
    shutil.copy("config.example.yaml", config)

    loaded = load_config(
        config,
        {
            "LLM_DECISION_MODEL": "gemini-decision-2",
            "LLM_DECISION_REASONING_EFFORT": "none",
            "LLM_DECISION_FALLBACK_MODEL": "gemini-decision-1",
        },
    )

    assert loaded.llm.decision is not None
    assert loaded.llm.decision.model == "gemini-decision-2"
    assert loaded.llm.decision.api == "decisions"
    assert loaded.llm.decision.base_url == "https://generativelanguage.googleapis.com/v1beta"
    assert loaded.llm.decision.fallback is not None
    assert loaded.llm.decision.fallback.model == "gemini-decision-1"
    assert loaded.llm.decision.fallback.api == "decisions"
    assert (
        loaded.llm.decision.fallback.base_url
        == "https://generativelanguage.googleapis.com/v1beta"
    )


def test_yaml_llm_is_ignored_and_env_is_the_only_source(tmp_path) -> None:
    data = valid_config()
    data["llm"] = {
        "enabled": True,
        "base_url": "http://yaml:11434",
        "model": "yaml-model",
        "minimum_confidence": 0.9,
        "chat": {"base_url": "http://yaml:11434", "model": "yaml-chat", "api": "ollama"},
    }
    config_path = write_config(tmp_path, data)

    ignored = load_config(config_path, {})
    assert ignored.llm.enabled is False
    assert ignored.llm.base_url is None
    assert ignored.llm.model is None
    assert ignored.llm.minimum_confidence is None
    assert ignored.llm.chat is None

    loaded = load_config(
        config_path,
        {
            "LLM_CHAT_BASE_URL": "http://env:11434",
            "LLM_CHAT_MODEL": "env-chat",
            "LLM_CHAT_READY_TIMEOUT_SECONDS": "7",
            "LLM_CHAT_LOAD_TIMEOUT_SECONDS": "21",
            "LLM_ENABLED": "true",
            "OLLAMA_BASE_URL": "http://legacy:11434",
            "OLLAMA_MODEL": "legacy-model",
            "LLM_MINIMUM_CONFIDENCE": "0.6",
        },
    )
    assert loaded.llm.chat is not None
    assert loaded.llm.chat.base_url == "http://env:11434"
    assert loaded.llm.chat.model == "env-chat"
    assert loaded.llm.chat.ready_timeout_seconds == 7
    assert loaded.llm.chat.load_timeout_seconds == 21
    assert loaded.llm.enabled is True
    assert loaded.llm.base_url == "http://legacy:11434"
    assert loaded.llm.model == "legacy-model"
    assert loaded.llm.minimum_confidence == 0.6


def test_the_fallback_inherits_the_reasoning_switch(tmp_path) -> None:
    """One setting, every host: a fallback that thinks for a minute is a surprise."""
    import shutil

    from avior_mediamanagement.config import load_config

    config = tmp_path / "config.yaml"
    shutil.copy("config.example.yaml", config)

    loaded = load_config(
        config,
        {
            "LLM_CHAT_BASE_URL": "http://a:11434",
            "LLM_CHAT_MODEL": "qwen3:8b",
            "LLM_CHAT_API": "ollama",
            "LLM_CHAT_REASONING_EFFORT": "none",
            "LLM_CHAT_FALLBACK_BASE_URL": "http://b:11434",
            "LLM_CHAT_FALLBACK_MODEL": "qwen3:8b-iq3_m",
            "LLM_CHAT_FALLBACK_API": "ollama",
        },
    )

    assert loaded.llm.chat is not None
    assert loaded.llm.chat.reasoning == "none"
    assert loaded.llm.chat.fallback is not None
    assert loaded.llm.chat.fallback.reasoning == "none"


def test_an_explicit_fallback_setting_wins(tmp_path) -> None:
    import shutil

    from avior_mediamanagement.config import load_config

    config = tmp_path / "config.yaml"
    shutil.copy("config.example.yaml", config)

    loaded = load_config(
        config,
        {
            "LLM_CHAT_BASE_URL": "http://a:11434",
            "LLM_CHAT_MODEL": "qwen3:8b",
            "LLM_CHAT_REASONING_EFFORT": "none",
            "LLM_CHAT_FALLBACK_BASE_URL": "http://b:11434",
            "LLM_CHAT_FALLBACK_MODEL": "m",
            "LLM_CHAT_FALLBACK_REASONING_EFFORT": "low",
        },
    )

    assert loaded.llm.chat.fallback.reasoning == "low"


def test_the_fallback_honours_a_think_switch_of_its_own(tmp_path) -> None:
    import shutil

    from avior_mediamanagement.config import load_config

    config = tmp_path / "config.yaml"
    shutil.copy("config.example.yaml", config)

    loaded = load_config(
        config,
        {
            "LLM_CHAT_BASE_URL": "http://a:11434",
            "LLM_CHAT_MODEL": "qwen3:8b",
            "LLM_CHAT_FALLBACK_BASE_URL": "http://b:11434",
            "LLM_CHAT_FALLBACK_MODEL": "m",
            "LLM_CHAT_FALLBACK_THINK": "false",
        },
    )

    assert loaded.llm.chat.fallback.reasoning == "none"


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


def test_scrape_low_score_threshold_is_read_from_maintenance_config(tmp_path: Path) -> None:
    from avior_mediamanagement.config import load_config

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
  scrape:
    low_score_threshold: 7.5
""",
        encoding="utf-8",
    )

    loaded = load_config(config)

    assert loaded.maintenance.scrape.low_score_threshold == 7.5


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


def test_the_chat_can_be_steered_entirely_from_the_environment(tmp_path) -> None:
    """Komodo sets env vars, not YAML: Gemini primary, local Ollama fallback."""
    import shutil

    from avior_mediamanagement.config import load_config

    config = tmp_path / "config.yaml"
    shutil.copy("config.example.yaml", config)

    loaded = load_config(
        config,
        {
            "LLM_CHAT_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
            "LLM_CHAT_MODEL": "gemini-2.5-flash",
            "LLM_CHAT_API": "openai",
            "LLM_CHAT_API_KEY": "gemini-key",
            "LLM_CHAT_FALLBACK_BASE_URL": "http://local:11434",
            "LLM_CHAT_FALLBACK_MODEL": "qwen3:8b",
            "LLM_CHAT_FALLBACK_API": "ollama",
            "LLM_CHAT_FALLBACK_NUM_CTX": "16384",
            "LLM_CHAT_TIMEOUT_SECONDS": "20",
            "LLM_CHAT_FALLBACK_TIMEOUT_SECONDS": "120",
        },
    )

    chat = loaded.llm.chat
    assert chat is not None
    assert chat.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert chat.model == "gemini-2.5-flash"
    assert chat.api == "openai"
    assert chat.api_key == "gemini-key"
    assert chat.fallback is not None
    assert chat.fallback.base_url == "http://local:11434"
    assert chat.fallback.model == "qwen3:8b"
    assert chat.fallback.api == "ollama"
    assert chat.fallback.num_ctx == 16384
    assert chat.fallback.api_key is None
    # The free-form query procedure is on by default; one env var switches it
    # off for an instance whose model writes filters worse than the fixed tools.
    assert chat.allow_queries is True
    switched_off = load_config(
        config,
        {
            "LLM_CHAT_BASE_URL": "http://a:11434",
            "LLM_CHAT_MODEL": "qwen3:8b",
            "LLM_CHAT_ALLOW_QUERIES": "false",
        },
    )
    assert switched_off.llm.chat is not None
    assert switched_off.llm.chat.allow_queries is False
    # The fallback has its own gate: it may take over a turn, but it must not
    # start a query of its own when the small model cannot write one.
    fallback_off = load_config(
        config,
        {
            "LLM_CHAT_BASE_URL": "http://a:11434",
            "LLM_CHAT_MODEL": "qwen3:8b",
            "LLM_CHAT_FALLBACK_BASE_URL": "http://b:11434",
            "LLM_CHAT_FALLBACK_MODEL": "qwen3:8b-iq3_m",
            "LLM_CHAT_FALLBACK_ALLOW_QUERIES": "false",
        },
    )
    assert fallback_off.llm.chat is not None
    assert fallback_off.llm.chat.fallback is not None
    assert fallback_off.llm.chat.fallback.allow_queries is False
    # Each host keeps its own budget; a hosted model should not wait as long as
    # a local one on a long list query.
    assert chat.timeout_seconds == 20
    assert chat.fallback.timeout_seconds == 120
