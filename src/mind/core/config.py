"""Configuration loading, validation, and permission policy."""

from __future__ import annotations

import fnmatch
import hashlib
import logging
import math
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CONFIG = "./mind.toml"
# Mirrors MCPManager.DEFAULT_CALL_TIMEOUT_MS; config must not import the MCP layer.
MCP_CALL_TIMEOUT_HINT_MS = 30000
REPORT_MAX_CHARS_MIN = 1024
REPORT_MAX_CHARS_MAX = 65536
REPORT_MAX_CHARS_DEFAULT = 4096
VAR_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)\}")
ALLOWED_ACTIONS = ("allow", "ask", "deny")
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
# `door` is the energy gate over our own echo; see `audio-pipeline.md`.
BARGE_IN_MODES = ("half-duplex", "aec", "door")
# ADR-0020: the voice is chosen once per turn; `zh` uses the Chinese voice for
# everything, `auto_turn` decides from the turn's first non-blank text.
VOICE_POLICIES = ("zh", "auto_turn")
BARGE_IN_DEFAULT = "half-duplex"
BARGE_IN_DOOR = "door"
# ADR-0023: the playback and capture port is one contract with one backend per
# platform. `auto` resolves to the platform's own; naming the other one is a
# configuration error, never a silent fallback.
PLAYER_AUTO = "auto"
PLAYER_ALSA = "alsa"
PLAYER_MINIAUDIO = "miniaudio"
PLAYER_CHOICES = (PLAYER_AUTO, PLAYER_MINIAUDIO, PLAYER_ALSA)
PLATFORM_PLAYER = PLAYER_MINIAUDIO if sys.platform == "darwin" else PLAYER_ALSA
# Qwen3-ASR's front end is fixed at 16 kHz; another rate would silently decode
# worse, so it is a configuration error.
QWEN3_ENGINE = "qwen3"
QWEN3_SAMPLE_RATE = 16000

TOP_KEYS = {"schema_version", "daemon", "llm", "context", "narration", "permissions", "tools", "memory", "subagent", "mcp", "audio", "voice", "reports"}
SECTION_KEYS: dict[str, set[str]] = {
    "daemon": {"socket_path", "log_level", "data_dir"},
    "llm": {
        "provider",
        "model",
        "base_url",
        "first_token_budget_ms",
        "request_timeout_ms",
        "context_budget_tokens",
        "completion_reserve_tokens",
    },
    "context": {
        "enabled",
        "compress_at",
        "resume_below",
        "min_recent_turns",
        "min_compress_turns",
        "max_compress_tokens",
        "summary_max_tokens",
        "summary_timeout_ms",
        "compress_first_token_ms",
        "fidelity_min",
        "memory_ops_max",
        "max_attempts_per_span",
        "max_span_bytes",
    },
    "narration": {
        "ack_threshold_ms",
        "progress_threshold_ms",
        "progress_interval_ms",
        "report_coalesce_ms",
        "report_hold_max_ms",
        "quiet_hours",
    },
    "permissions": {"default", "timeout_text_ms", "timeout_voice_ms", "reask_max_per_turn", "rules"},
    "tools": {"result_max_bytes", "retry_max", "denial_max_per_turn", "max_tool_rounds", "inline", "inline_timeout_ms"},
    "subagent": {"max_steps", "timeout_ms", "token_budget"},
    "audio": {
        "enabled",
        "asr_model_dir",
        "tts_model_dir",
        "sample_rate",
        "frame_ms",
        "vad_threshold",
        "end_silence_ms",
        "min_speech_ms",
        "pre_roll_ms",
        "tail_pad_ms",
        "aec",
        "aec_delay_ms",
        "tts_threads",
        "asr_threads",
        "asr_max_utterance_s",
        "voice_max_tokens",
        "tts_speaker",
        "tts_speed",
        "tts_silence_scale",
        "tts_engine",
        "asr_engine",
        "gpt_sovits_url",
        "gpt_sovits_ref_audio",
        "gpt_sovits_prompt_text",
        "gpt_sovits_prompt_lang",
        "gpt_sovits_text_lang",
        "gpt_sovits_streaming",
        "gpt_sovits_autostart",
        "gpt_sovits_repo",
        "gpt_sovits_python",
        "gpt_sovits_config",
        "qwen3_tts_url",
        "qwen3_tts_voice",
        "qwen3_tts_voice_zh",
        "qwen3_tts_max_seconds",
        "qwen3_tts_autostart",
        "qwen3_tts_binary",
        "qwen3_tts_model",
        "qwen3_tts_device",
        "qwen3_tts_model_dir",
        "edge_voice",
        "edge_voice_zh",
        "edge_rate",
        "edge_pitch",
        "voice_policy",
        "tts_timeout_ms",
        "edge_pad_lead_ms",
        "edge_pad_tail_ms",
        "trigger",
        "player",
        "input_device",
        "output_device",
        "quiet_hours",
        "playback_margin_ms",
        "speech_queue_max",
    },
    "memory": {
        "permanent_budget_tokens",
        "retrieval_top_k",
        "retrieval_max_bytes",
        "session_retention_days",
    },
    "mcp": {"servers"},
    "voice": {"enabled", "quiet_hours"},
    "reports": {"max_chars"},
}
SERVER_KEYS = {"transport", "command", "args", "url", "allowed_commands", "allowed_roots"}


class ConfigError(Exception):
    """A configuration problem that must stop startup."""

    def __init__(self, code: str, field: str, reason: str) -> None:
        super().__init__(f"{code}: {field}: {reason}")
        self.code = code
        self.field = field
        self.reason = reason


def resolve_player(player: str) -> str:
    """The backend this host will play and record through (ADR-0023).

    The one place the platform rule lives: `auto` becomes `PLATFORM_PLAYER`, and
    naming a backend this platform does not have is refused instead of falling
    back. Read the module global at call time so tests can stand in another
    platform.
    """
    if player not in PLAYER_CHOICES:
        raise ConfigError(
            "ERR-CFG-004", "audio.player", f"expected one of: {', '.join(PLAYER_CHOICES)}"
        )
    if player not in (PLAYER_AUTO, PLATFORM_PLAYER):
        raise ConfigError(
            "ERR-CFG-004",
            "audio.player",
            f"the {player} backend is not available on this platform; expected one of: "
            f"{PLAYER_AUTO}, {PLATFORM_PLAYER}",
        )
    return PLATFORM_PLAYER if player == PLAYER_AUTO else player


@dataclass(frozen=True)
class Decision:
    action: str
    rule_id: str | None = None


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "ollama"
    model: str = "qwen3:14b"
    base_url: str = "http://127.0.0.1:11434"
    first_token_budget_ms: int = 1000
    request_timeout_ms: int = 120000
    context_budget_tokens: int = 24000
    completion_reserve_tokens: int = 1024


@dataclass(frozen=True)
class ContextConfig:
    enabled: bool = True
    compress_at: float = 0.80
    resume_below: float = 0.65
    min_recent_turns: int = 8
    min_compress_turns: int = 4
    max_compress_tokens: int = 12000
    summary_max_tokens: int = 600
    summary_timeout_ms: int = 30000
    compress_first_token_ms: int = 20000
    fidelity_min: float = 0.80
    memory_ops_max: int = 1
    max_attempts_per_span: int = 3
    max_span_bytes: int = 2097152


@dataclass(frozen=True)
class NarrationConfig:
    ack_threshold_ms: int = 800
    progress_threshold_ms: int = 20000
    progress_interval_ms: int = 60000
    report_coalesce_ms: int = 1500
    report_hold_max_ms: int = 60000
    quiet_hours: tuple[str, ...] = ()


@dataclass(frozen=True)
class PermissionRule:
    name: str
    action: str
    arg_match: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PermissionsConfig:
    default: str = "deny"
    timeout_text_ms: int = 120000
    timeout_voice_ms: int = 10000
    reask_max_per_turn: int = 1
    rules: tuple[PermissionRule, ...] = ()


@dataclass(frozen=True)
class ToolsConfig:
    result_max_bytes: int = 32768
    retry_max: int = 2
    denial_max_per_turn: int = 2
    max_tool_rounds: int = 8
    inline: tuple[str, ...] = ()
    inline_timeout_ms: int = 25000


@dataclass(frozen=True)
class SubagentConfig:
    max_steps: int = 20
    timeout_ms: int = 25000
    token_budget: int = 100000


@dataclass(frozen=True)
class AudioConfig:
    enabled: bool = False
    asr_model_dir: str = ""
    tts_model_dir: str = ""
    sample_rate: int = 16000
    frame_ms: int = 32
    vad_threshold: float = 0.02
    end_silence_ms: int = 500
    min_speech_ms: int = 200
    pre_roll_ms: int = 300
    tail_pad_ms: int = 300
    aec: bool = True
    aec_delay_ms: int = 0
    tts_threads: int = 8
    asr_threads: int = 4
    asr_max_utterance_s: int = 30
    voice_max_tokens: int = 0
    tts_speaker: int = 14
    tts_speed: float = 1.0
    tts_silence_scale: float = 1.0
    tts_engine: str = "edge"
    asr_engine: str = "sherpa"
    gpt_sovits_url: str = "http://127.0.0.1:9880"
    gpt_sovits_ref_audio: str = ""
    gpt_sovits_prompt_text: str = ""
    gpt_sovits_prompt_lang: str = "en"
    gpt_sovits_text_lang: str = "en"
    gpt_sovits_streaming: int = 0
    gpt_sovits_autostart: bool = False
    gpt_sovits_repo: str = ""
    gpt_sovits_python: str = "python3"
    gpt_sovits_config: str = ""
    qwen3_tts_url: str = "http://127.0.0.1:8080"
    qwen3_tts_voice: str = "ryan"
    qwen3_tts_voice_zh: str = "dylan"
    qwen3_tts_max_seconds: float = 30.0
    qwen3_tts_autostart: bool = False
    qwen3_tts_binary: str = "speech"
    qwen3_tts_model: str = "qwen3-tts-1.7b"
    qwen3_tts_device: str = "auto"
    qwen3_tts_model_dir: str = ""
    edge_voice: str = "en-US-GuyNeural"
    edge_voice_zh: str = "zh-CN-YunxiNeural"
    edge_rate: str = "+20%"
    edge_pitch: str = "+0Hz"
    voice_policy: str = "zh"
    tts_timeout_ms: int = 15000
    edge_pad_lead_ms: int = 200
    edge_pad_tail_ms: int = 900
    trigger: str = "continuous"
    player: str = PLAYER_AUTO
    input_device: str = ""
    output_device: str = ""
    quiet_hours: tuple[str, ...] = ()
    playback_margin_ms: int = 200
    speech_queue_max: int = 8


@dataclass(frozen=True)
class MemoryConfig:
    permanent_budget_tokens: int = 2000
    retrieval_top_k: int = 8
    retrieval_max_bytes: int = 16384
    session_retention_days: int = 0


@dataclass(frozen=True)
class ReportConfig:
    max_chars: int = REPORT_MAX_CHARS_DEFAULT


@dataclass(frozen=True)
class ServerConfig:
    name: str
    transport: str
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    allowed_commands: tuple[str, ...] = ()
    allowed_roots: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    path: Path
    data_dir: Path
    socket_path: Path
    log_level: str
    llm: LLMConfig
    context: ContextConfig
    narration: NarrationConfig
    permissions: PermissionsConfig
    tools: ToolsConfig
    subagent: SubagentConfig
    audio: AudioConfig
    memory: MemoryConfig
    reports: ReportConfig
    servers: tuple[ServerConfig, ...]
    barge_in: str = "half-duplex"
    barge_in_door: float = 0.0
    echo_residual_rms: float = 0.0

    def decision_for(self, server: str, tool: str, args: dict[str, Any]) -> Decision:
        key = f"{server}.{tool}"
        result = Decision(self.permissions.default)
        for rule in self.permissions.rules:
            if not fnmatch.fnmatchcase(key, rule.name):
                continue
            if not _args_match(rule.arg_match, args):
                continue
            result = Decision(rule.action, rule.name)
        return result


def _args_match(expected: dict[str, str], args: dict[str, Any]) -> bool:
    for name, pattern in expected.items():
        value = args.get(name)
        if not isinstance(value, str) or not fnmatch.fnmatchcase(value, pattern):
            return False
    return True


def _expand(value: str, field_name: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name == "MIND_PYTHON":
            return sys.executable
        resolved = os.environ.get(name, "")
        if not resolved:
            raise ConfigError("ERR-CFG-005", field_name, f"environment variable {name} is empty")
        return resolved

    return VAR_PATTERN.sub(replace, value)


def _require(condition: bool, code: str, field_name: str, reason: str) -> None:
    if not condition:
        raise ConfigError(code, field_name, reason)


def _check_keys(table: dict[str, Any], allowed: set[str], prefix: str) -> None:
    for key in table:
        if key not in allowed:
            name = f"{prefix}.{key}" if prefix else key
            raise ConfigError("ERR-CFG-003", name, "unknown key")


def _int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("ERR-CFG-004", field_name, f"expected integer, got {type(value).__name__}")
    return value


def _str(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError("ERR-CFG-004", field_name, f"expected string, got {type(value).__name__}")
    return value


def _float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError("ERR-CFG-004", field_name, f"expected number, got {type(value).__name__}")
    return float(value)


def _patterns(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ConfigError("ERR-CFG-004", field_name, "expected array of patterns")
    patterns: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or any(char.isspace() for char in item):
            raise ConfigError("ERR-CFG-004", field_name, f"invalid pattern: {item!r}")
        patterns.append(item)
    return tuple(patterns)


def _resolve(base: Path, value: str, field_name: str) -> Path:
    expanded = Path(_expand(value, field_name)).expanduser()
    return expanded if expanded.is_absolute() else (base / expanded)


def _socket_path(raw: str, base: Path, config_path: Path) -> Path:
    if raw:
        return _resolve(base, raw, "daemon.socket_path")
    digest = hashlib.sha256(str(config_path).encode()).hexdigest()[:8]
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / f"mind-{digest}.sock"
    return Path("/tmp") / f"mind-{os.getuid()}-{digest}.sock"


def _rules(raw: dict[str, Any]) -> tuple[PermissionRule, ...]:
    rules: list[PermissionRule] = []
    for name, value in raw.items():
        if isinstance(value, str):
            action, arg_match = value, {}
        elif isinstance(value, dict):
            _check_keys(value, {"action", "arg_match"}, f"permissions.rules.{name}")
            action = value.get("action")
            arg_match = value.get("arg_match", {})
            if not isinstance(arg_match, dict):
                raise ConfigError("ERR-CFG-004", f"permissions.rules.{name}.arg_match", "expected table")
        else:
            raise ConfigError("ERR-CFG-004", f"permissions.rules.{name}", "expected string or table")
        if action not in ALLOWED_ACTIONS:
            raise ConfigError("ERR-CFG-007", f"permissions.rules.{name}", f"invalid action {action!r}")
        if not TOOL_NAME_PATTERN.match(name.replace("*", "x")):
            raise ConfigError("ERR-CFG-004", f"permissions.rules.{name}", "invalid tool name pattern")
        rules.append(PermissionRule(name, action, dict(arg_match)))
    return tuple(rules)


def _servers(raw: dict[str, Any]) -> tuple[ServerConfig, ...]:
    servers: list[ServerConfig] = []
    for name, value in raw.items():
        if not isinstance(value, dict):
            raise ConfigError("ERR-CFG-004", f"mcp.servers.{name}", "expected table")
        _check_keys(value, SERVER_KEYS, f"mcp.servers.{name}")
        transport = _str(value.get("transport"), f"mcp.servers.{name}.transport")
        if transport not in ("stdio", "http"):
            raise ConfigError("ERR-CFG-004", f"mcp.servers.{name}.transport", "expected stdio or http")
        command = args = url = None
        allowed_commands: tuple[str, ...] = ()
        allowed_roots: tuple[str, ...] = ()
        if transport == "stdio":
            command = _expand(_str(value.get("command"), f"mcp.servers.{name}.command"), f"mcp.servers.{name}.command")
            raw_args = value.get("args", [])
            if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
                raise ConfigError("ERR-CFG-004", f"mcp.servers.{name}.args", "expected list of strings")
            args = tuple(_expand(a, f"mcp.servers.{name}.args") for a in raw_args)
            allowed_commands = tuple(value.get("allowed_commands", []))
        else:
            url = _str(value.get("url"), f"mcp.servers.{name}.url")
        raw_roots = value.get("allowed_roots", [])
        if not isinstance(raw_roots, list):
            raise ConfigError("ERR-CFG-004", f"mcp.servers.{name}.allowed_roots", "expected list")
        roots = tuple(str(_resolve(Path.cwd(), str(r), f"mcp.servers.{name}.allowed_roots")) for r in raw_roots)
        servers.append(
            ServerConfig(
                name=name,
                transport=transport,
                command=command,
                args=args or (),
                url=url,
                allowed_commands=allowed_commands,
                allowed_roots=allowed_roots or roots,
            )
        )
    return tuple(servers)


def _barge_in(value: object) -> str:
    """The calibration tool writes this, not a human: an unknown value must not stop startup."""
    if value in BARGE_IN_MODES:
        return str(value)
    logging.getLogger(__name__).warning(
        "calibration barge_in=%r is not one of %s; using %s",
        value,
        ", ".join(BARGE_IN_MODES),
        BARGE_IN_DEFAULT,
    )
    return BARGE_IN_DEFAULT


def _measured_level(value: object) -> float:
    """A positive level written by calibration; a malformed value must not stop startup.

    `bool` is refused before `float()` sees it: `True` would become 1.0 and a
    door at 1.0 never opens, silently. So is anything non-finite for the same
    reason.
    """
    if isinstance(value, bool):
        return 0.0
    try:
        level = float(value)  # calibration writes numbers; a string here is a mistake
    except (TypeError, ValueError):
        return 0.0
    return level if math.isfinite(level) and level > 0 else 0.0


def _barge_in_mode(mode: str, door: float, residual: float) -> str:
    """`door` without a measured threshold and residual cannot decide anything."""
    if mode == BARGE_IN_DOOR and door <= 0:
        logging.getLogger(__name__).warning(
            "calibration barge_in=door without barge_in_door; using %s", BARGE_IN_DEFAULT
        )
        return BARGE_IN_DEFAULT
    if mode == BARGE_IN_DOOR and residual <= 0:
        # Files written before the door judged the residual have a threshold but
        # no residual to compare it with; the gate would run on the wrong signal.
        logging.getLogger(__name__).warning(
            "calibration barge_in=door without echo_residual_rms; using %s", BARGE_IN_DEFAULT
        )
        return BARGE_IN_DEFAULT
    return mode


def _calibration_overrides(data_dir: Path) -> dict[str, object]:
    import tomllib

    path = data_dir / "calibration.toml"
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return {key: value for key, value in data.items() if key not in ("schema_version", "calibrated_at")}


def load(path: Path | None = None) -> Config:
    """Read, validate, and resolve the configuration."""
    candidate = path or Path(os.environ.get("MIND_CONFIG", DEFAULT_CONFIG))
    config_path = Path(candidate).expanduser().resolve()
    if not config_path.exists():
        raise ConfigError("ERR-CFG-001", str(config_path), "configuration file not found")
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError("ERR-CFG-002", str(config_path), str(exc)) from exc

    _check_keys(raw, TOP_KEYS, "")
    for section in SECTION_KEYS:
        if section in raw:
            _require(isinstance(raw[section], dict), "ERR-CFG-004", section, "expected table")
            _check_keys(raw[section], SECTION_KEYS[section], section)

    base = config_path.parent
    daemon = raw.get("daemon", {})
    llm = raw.get("llm", {})
    context = raw.get("context", {})
    narration = raw.get("narration", {})
    permissions = raw.get("permissions", {})
    tools = raw.get("tools", {})
    subagent = raw.get("subagent", {})
    audio = raw.get("audio", {})
    memory = raw.get("memory", {})
    reports = raw.get("reports", {})

    data_dir = _resolve(base, daemon.get("data_dir") or ".mind", "daemon.data_dir")
    socket_path = _socket_path(daemon.get("socket_path", ""), base, config_path)

    narration_cfg = NarrationConfig(
        ack_threshold_ms=_int(narration.get("ack_threshold_ms", 800), "narration.ack_threshold_ms"),
        progress_threshold_ms=_int(narration.get("progress_threshold_ms", 20000), "narration.progress_threshold_ms"),
        progress_interval_ms=_int(narration.get("progress_interval_ms", 60000), "narration.progress_interval_ms"),
        report_coalesce_ms=_int(narration.get("report_coalesce_ms", 1500), "narration.report_coalesce_ms"),
        report_hold_max_ms=_int(
            narration.get("report_hold_max_ms", 60000), "narration.report_hold_max_ms"
        ),
        quiet_hours=tuple(narration.get("quiet_hours", [])),
    )
    _require(
        1 <= narration_cfg.ack_threshold_ms < narration_cfg.progress_threshold_ms < narration_cfg.progress_interval_ms,
        "ERR-CFG-004",
        "narration",
        "expected 1 <= ack < progress < interval",
    )
    _require(
        narration_cfg.report_hold_max_ms >= 0,
        "ERR-CFG-004",
        "narration.report_hold_max_ms",
        "expected >= 0",
    )

    tools_cfg = ToolsConfig(
        result_max_bytes=_int(tools.get("result_max_bytes", 32768), "tools.result_max_bytes"),
        retry_max=_int(tools.get("retry_max", 2), "tools.retry_max"),
        denial_max_per_turn=_int(tools.get("denial_max_per_turn", 2), "tools.denial_max_per_turn"),
        max_tool_rounds=_int(tools.get("max_tool_rounds", 8), "tools.max_tool_rounds"),
        inline=_patterns(tools.get("inline", []), "tools.inline"),
        inline_timeout_ms=_int(tools.get("inline_timeout_ms", 25000), "tools.inline_timeout_ms"),
    )
    _require(tools_cfg.result_max_bytes >= 1024, "ERR-CFG-004", "tools.result_max_bytes", "expected >= 1024")
    _require(tools_cfg.inline_timeout_ms > 0, "ERR-CFG-004", "tools.inline_timeout_ms", "expected > 0")
    if tools_cfg.inline and tools_cfg.inline_timeout_ms >= MCP_CALL_TIMEOUT_HINT_MS:
        logging.getLogger(__name__).warning(
            "tools.inline_timeout_ms=%s is not below the MCP call timeout (%s ms); "
            "an inline tool call will be abandoned by the client first",
            tools_cfg.inline_timeout_ms,
            MCP_CALL_TIMEOUT_HINT_MS,
        )

    permissions_cfg = PermissionsConfig(
        default=_str(permissions.get("default", "deny"), "permissions.default"),
        timeout_text_ms=_int(permissions.get("timeout_text_ms", 120000), "permissions.timeout_text_ms"),
        timeout_voice_ms=_int(permissions.get("timeout_voice_ms", 10000), "permissions.timeout_voice_ms"),
        reask_max_per_turn=_int(permissions.get("reask_max_per_turn", 1), "permissions.reask_max_per_turn"),
        rules=_rules(permissions.get("rules", {})),
    )
    _require(permissions_cfg.default in ALLOWED_ACTIONS, "ERR-CFG-007", "permissions.default", "invalid action")

    servers = _servers(raw.get("mcp", {}).get("servers", {}))
    for server in servers:
        for root in server.allowed_roots:
            _require(Path(root).exists(), "ERR-CFG-006", f"mcp.servers.{server.name}.allowed_roots", f"{root} does not exist")

    calibration = _calibration_overrides(data_dir)
    door = _measured_level(calibration.get("barge_in_door", 0.0))
    echo_residual = _measured_level(calibration.get("echo_residual_rms", 0.0))
    audio_cfg = AudioConfig(
        enabled=bool(audio.get("enabled", False)),
        asr_model_dir=str(_resolve(base, audio.get("asr_model_dir", ""), "audio.asr_model_dir"))
        if audio.get("asr_model_dir")
        else "",
        tts_model_dir=str(_resolve(base, audio.get("tts_model_dir", ""), "audio.tts_model_dir"))
        if audio.get("tts_model_dir")
        else "",
        sample_rate=_int(audio.get("sample_rate", 16000), "audio.sample_rate"),
        frame_ms=_int(audio.get("frame_ms", 32), "audio.frame_ms"),
        vad_threshold=float(calibration.get("vad_threshold", audio.get("vad_threshold", 0.02))),
        end_silence_ms=_int(audio.get("end_silence_ms", 1200), "audio.end_silence_ms"),
        min_speech_ms=_int(audio.get("min_speech_ms", 200), "audio.min_speech_ms"),
        pre_roll_ms=_int(audio.get("pre_roll_ms", 500), "audio.pre_roll_ms"),
        tail_pad_ms=_int(audio.get("tail_pad_ms", 600), "audio.tail_pad_ms"),
        aec=bool(calibration.get("aec", audio.get("aec", True))),
        aec_delay_ms=_int(calibration.get("delay_ms", audio.get("aec_delay_ms", 0)), "audio.aec_delay_ms"),
        tts_threads=_int(audio.get("tts_threads", 8), "audio.tts_threads"),
        asr_threads=_int(audio.get("asr_threads", 4), "audio.asr_threads"),
        asr_max_utterance_s=_int(
            audio.get("asr_max_utterance_s", 30), "audio.asr_max_utterance_s"
        ),
        voice_max_tokens=_int(audio.get("voice_max_tokens", 0), "audio.voice_max_tokens"),
        tts_speaker=_int(audio.get("tts_speaker", 14), "audio.tts_speaker"),
        tts_speed=float(audio.get("tts_speed", 1.0)),
        tts_silence_scale=float(audio.get("tts_silence_scale", 1.0)),
        tts_engine=str(audio.get("tts_engine", "edge")),
        asr_engine=str(audio.get("asr_engine", "sherpa")),
        gpt_sovits_url=str(audio.get("gpt_sovits_url", "http://127.0.0.1:9880")),
        gpt_sovits_ref_audio=str(audio.get("gpt_sovits_ref_audio", "")),
        gpt_sovits_prompt_text=str(audio.get("gpt_sovits_prompt_text", "")),
        gpt_sovits_prompt_lang=str(audio.get("gpt_sovits_prompt_lang", "en")),
        gpt_sovits_text_lang=str(audio.get("gpt_sovits_text_lang", "en")),
        gpt_sovits_streaming=_int(audio.get("gpt_sovits_streaming", 0), "audio.gpt_sovits_streaming"),
        gpt_sovits_autostart=bool(audio.get("gpt_sovits_autostart", False)),
        gpt_sovits_repo=str(audio.get("gpt_sovits_repo", "")),
        gpt_sovits_python=str(audio.get("gpt_sovits_python", "python3")),
        gpt_sovits_config=str(audio.get("gpt_sovits_config", "")),
        qwen3_tts_url=str(audio.get("qwen3_tts_url", "http://127.0.0.1:8080")),
        qwen3_tts_voice=str(audio.get("qwen3_tts_voice", "ryan")),
        qwen3_tts_voice_zh=str(audio.get("qwen3_tts_voice_zh", "dylan")),
        qwen3_tts_max_seconds=float(audio.get("qwen3_tts_max_seconds", 30.0)),
        qwen3_tts_autostart=bool(audio.get("qwen3_tts_autostart", False)),
        qwen3_tts_binary=str(audio.get("qwen3_tts_binary", "speech")),
        qwen3_tts_model=str(audio.get("qwen3_tts_model", "qwen3-tts-1.7b")),
        qwen3_tts_device=str(audio.get("qwen3_tts_device", "auto")),
        qwen3_tts_model_dir=str(audio.get("qwen3_tts_model_dir", "")),
        edge_voice=str(audio.get("edge_voice", "en-US-GuyNeural")),
        edge_voice_zh=str(audio.get("edge_voice_zh", "zh-CN-YunxiNeural")),
        edge_rate=str(audio.get("edge_rate", "+20%")),
        edge_pitch=str(audio.get("edge_pitch", "+0Hz")),
        voice_policy=str(audio.get("voice_policy", "zh")),
        tts_timeout_ms=_int(audio.get("tts_timeout_ms", 15000), "audio.tts_timeout_ms"),
        edge_pad_lead_ms=_int(audio.get("edge_pad_lead_ms", 200), "audio.edge_pad_lead_ms"),
        edge_pad_tail_ms=_int(audio.get("edge_pad_tail_ms", 900), "audio.edge_pad_tail_ms"),
        trigger=str(audio.get("trigger", "continuous")),
        player=str(audio.get("player", PLAYER_AUTO)),
        input_device=str(audio.get("input_device", "")),
        output_device=str(audio.get("output_device", "")),
        quiet_hours=tuple(audio.get("quiet_hours", [])),
        playback_margin_ms=_int(audio.get("playback_margin_ms", 200), "audio.playback_margin_ms"),
        speech_queue_max=_int(audio.get("speech_queue_max", 8), "audio.speech_queue_max"),
    )
    _require(
        audio_cfg.playback_margin_ms >= 0,
        "ERR-CFG-004",
        "audio.playback_margin_ms",
        "expected >= 0",
    )
    _require(
        audio_cfg.speech_queue_max >= 1,
        "ERR-CFG-004",
        "audio.speech_queue_max",
        "expected >= 1",
    )
    _require(
        not (audio_cfg.asr_engine == QWEN3_ENGINE and audio_cfg.sample_rate != QWEN3_SAMPLE_RATE),
        "ERR-CFG-007",
        "audio.sample_rate",
        f"{QWEN3_ENGINE} needs {QWEN3_SAMPLE_RATE}",
    )
    _require(
        audio_cfg.voice_policy in VOICE_POLICIES,
        "ERR-CFG-004",
        "audio.voice_policy",
        ", ".join(VOICE_POLICIES),
    )
    resolve_player(audio_cfg.player)
    _require(
        audio_cfg.tts_timeout_ms > 0,
        "ERR-CFG-004",
        "audio.tts_timeout_ms",
        "expected > 0",
    )
    _require(
        audio_cfg.edge_pad_lead_ms >= 0,
        "ERR-CFG-004",
        "audio.edge_pad_lead_ms",
        "expected >= 0",
    )
    _require(
        audio_cfg.edge_pad_tail_ms >= 0,
        "ERR-CFG-004",
        "audio.edge_pad_tail_ms",
        "expected >= 0",
    )
    _require(
        bool(audio_cfg.qwen3_tts_url.strip()),
        "ERR-CFG-004",
        "audio.qwen3_tts_url",
        "expected a URL",
    )
    _require(
        audio_cfg.qwen3_tts_max_seconds > 0,
        "ERR-CFG-004",
        "audio.qwen3_tts_max_seconds",
        "expected > 0",
    )
    _require(
        not (audio_cfg.qwen3_tts_autostart and not audio_cfg.qwen3_tts_binary.strip()),
        "ERR-CFG-004",
        "audio.qwen3_tts_binary",
        "qwen3_tts_autostart needs the speech.cpp executable",
    )

    reports_cfg = ReportConfig(
        max_chars=_int(reports.get("max_chars", REPORT_MAX_CHARS_DEFAULT), "reports.max_chars")
    )
    _require(
        REPORT_MAX_CHARS_MIN <= reports_cfg.max_chars <= REPORT_MAX_CHARS_MAX,
        "ERR-CFG-004",
        "reports.max_chars",
        f"expected {REPORT_MAX_CHARS_MIN} <= max_chars <= {REPORT_MAX_CHARS_MAX}",
    )

    subagent_cfg = SubagentConfig(
        max_steps=_int(subagent.get("max_steps", 20), "subagent.max_steps"),
        timeout_ms=_int(subagent.get("timeout_ms", 25000), "subagent.timeout_ms"),
        token_budget=_int(subagent.get("token_budget", 100000), "subagent.token_budget"),
    )
    _require(subagent_cfg.timeout_ms > 0, "ERR-CFG-004", "subagent.timeout_ms", "expected > 0")
    if subagent_cfg.timeout_ms >= MCP_CALL_TIMEOUT_HINT_MS:
        logging.getLogger(__name__).warning(
            "subagent.timeout_ms=%s is not below the MCP call timeout (%s ms); "
            "the client abandons the child before it can return a partial summary",
            subagent_cfg.timeout_ms,
            MCP_CALL_TIMEOUT_HINT_MS,
        )

    context_cfg = ContextConfig(
        enabled=bool(context.get("enabled", True)),
        compress_at=_float(context.get("compress_at", 0.80), "context.compress_at"),
        resume_below=_float(context.get("resume_below", 0.65), "context.resume_below"),
        min_recent_turns=_int(context.get("min_recent_turns", 8), "context.min_recent_turns"),
        min_compress_turns=_int(context.get("min_compress_turns", 4), "context.min_compress_turns"),
        max_compress_tokens=_int(context.get("max_compress_tokens", 12000), "context.max_compress_tokens"),
        summary_max_tokens=_int(context.get("summary_max_tokens", 600), "context.summary_max_tokens"),
        summary_timeout_ms=_int(context.get("summary_timeout_ms", 30000), "context.summary_timeout_ms"),
        compress_first_token_ms=_int(
            context.get("compress_first_token_ms", 20000), "context.compress_first_token_ms"
        ),
        fidelity_min=_float(context.get("fidelity_min", 0.80), "context.fidelity_min"),
        memory_ops_max=_int(context.get("memory_ops_max", 1), "context.memory_ops_max"),
        max_attempts_per_span=_int(context.get("max_attempts_per_span", 3), "context.max_attempts_per_span"),
        max_span_bytes=_int(context.get("max_span_bytes", 2097152), "context.max_span_bytes"),
    )
    _require(context_cfg.resume_below > 0, "ERR-CFG-004", "context.resume_below", "expected > 0")
    _require(
        context_cfg.resume_below < context_cfg.compress_at <= 1,
        "ERR-CFG-004",
        "context.compress_at",
        "expected resume_below < compress_at <= 1",
    )
    _require(
        context_cfg.compress_first_token_ms < context_cfg.summary_timeout_ms,
        "ERR-CFG-004",
        "context.compress_first_token_ms",
        "expected < context.summary_timeout_ms",
    )
    _require(
        0 <= context_cfg.fidelity_min <= 1, "ERR-CFG-004", "context.fidelity_min", "expected 0 <= value <= 1"
    )
    _require(context_cfg.memory_ops_max >= 0, "ERR-CFG-004", "context.memory_ops_max", "expected >= 0")
    _require(context_cfg.min_compress_turns >= 1, "ERR-CFG-004", "context.min_compress_turns", "expected >= 1")
    _require(context_cfg.min_recent_turns >= 1, "ERR-CFG-004", "context.min_recent_turns", "expected >= 1")
    _require(context_cfg.summary_max_tokens > 0, "ERR-CFG-004", "context.summary_max_tokens", "expected > 0")
    _require(context_cfg.max_attempts_per_span >= 1, "ERR-CFG-004", "context.max_attempts_per_span", "expected >= 1")
    _require(context_cfg.max_span_bytes > 0, "ERR-CFG-004", "context.max_span_bytes", "expected > 0")
    _require(context_cfg.max_compress_tokens > 0, "ERR-CFG-004", "context.max_compress_tokens", "expected > 0")
    context_budget_tokens = _int(llm.get("context_budget_tokens", 24000), "llm.context_budget_tokens")
    completion_reserve_tokens = _int(
        llm.get("completion_reserve_tokens", 1024), "llm.completion_reserve_tokens"
    )
    _require(
        completion_reserve_tokens < context_budget_tokens,
        "ERR-CFG-004",
        "llm.completion_reserve_tokens",
        "expected < llm.context_budget_tokens",
    )
    return Config(
        path=config_path,
        data_dir=data_dir,
        socket_path=socket_path,
        log_level=_str(daemon.get("log_level", "info"), "daemon.log_level"),
        llm=LLMConfig(
            provider=_str(llm.get("provider", "ollama"), "llm.provider"),
            model=_str(llm.get("model", "qwen3:14b"), "llm.model"),
            base_url=_str(llm.get("base_url", "http://127.0.0.1:11434"), "llm.base_url"),
            first_token_budget_ms=_int(llm.get("first_token_budget_ms", 1000), "llm.first_token_budget_ms"),
            request_timeout_ms=_int(llm.get("request_timeout_ms", 120000), "llm.request_timeout_ms"),
            context_budget_tokens=context_budget_tokens,
            completion_reserve_tokens=completion_reserve_tokens,
        ),
        context=context_cfg,
        narration=narration_cfg,
        subagent=subagent_cfg,
        permissions=permissions_cfg,
        tools=tools_cfg,
        audio=audio_cfg,
        memory=MemoryConfig(
            permanent_budget_tokens=_int(memory.get("permanent_budget_tokens", 2000), "memory.permanent_budget_tokens"),
            retrieval_top_k=_int(memory.get("retrieval_top_k", 8), "memory.retrieval_top_k"),
            retrieval_max_bytes=_int(memory.get("retrieval_max_bytes", 16384), "memory.retrieval_max_bytes"),
            session_retention_days=_int(memory.get("session_retention_days", 0), "memory.session_retention_days"),
        ),
        reports=reports_cfg,
        servers=servers,
        barge_in=_barge_in_mode(
            _barge_in(calibration.get("barge_in", BARGE_IN_DEFAULT)),
            door,
            echo_residual,
        ),
        barge_in_door=door,
        echo_residual_rms=echo_residual,
    )
