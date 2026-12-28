"""Configuration loading for a local, owner-selected model runner."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import re
from types import MappingProxyType
import tomllib

from .capabilities import CATALOGUE


class ConfigError(ValueError):
    """Raised for a configuration that would make runtime behaviour ambiguous."""


@dataclass(frozen=True)
class ModelConfig:
    command: tuple[str, ...]
    timeout_seconds: int
    max_output_chars: int
    use_stdin: bool


@dataclass(frozen=True)
class AgentConfig:
    """N8b: the owner's local model that thinks and runs NOVA OS step by step."""

    model: ModelConfig
    max_steps: int = 8


AGENT_MAX_STEPS = 20


@dataclass(frozen=True)
class ConversationConfig:
    history_turns: int
    memory_results: int


@dataclass(frozen=True)
class DesktopConfig:
    """N1: what the desktop bridge may touch. Nothing outside these lists."""

    apps: Mapping[str, tuple[str, ...]]
    folders: tuple[Path, ...]
    confirm_all_actions: bool
    # N5: where docs.create writes (None: the skill is off), and whether
    # music.play may hand the words to Spotify's own search (Spotify goes online).
    documents_folder: Path | None = None
    spotify_search: bool = False
    # N7: PC control (system.info, volume.set, apps.close, web.open, temp.clean)
    # and the quick commands; off unless the owner turns it on. web.open opens
    # only these sites, by name.
    pc_control: bool = False
    sites: Mapping[str, str] = MappingProxyType({})
    # N8: NOVA AI runs NOVA OS from this disk image in QEMU (None: off).
    nova_os_image: Path | None = None
    nova_os_qemu: str | None = None


@dataclass(frozen=True)
class VoiceConfig:
    """N2: the programs that hear and speak. NovaCore only sees text lines."""

    listener: tuple[str, ...]
    speaker: tuple[str, ...] | None
    wake_words: tuple[str, ...]
    # N2b: how long a spoken offer waits for yes or no before it expires.
    confirm_seconds: int = 30


@dataclass(frozen=True)
class LearningConfig:
    """N4d: whether NOVA keeps lessons from the owner's yes and no (teaching.py)."""

    enabled: bool = False
    trust_learned: bool = True


@dataclass(frozen=True)
class McpConfig:
    """N6: the capabilities an MCP client may call (mcp_server.py). Nothing else."""

    tools: tuple[str, ...]


# Capabilities an MCP client may never be given, and why.
NOT_FOR_MCP = {
    "memory.save": "it needs your typed yes, and MCP cannot carry that from NOVA's own window",
    "timer.set": "it announces in NOVA's own window, and an MCP server has none",
    "apps.close": "it needs your typed yes, and MCP cannot carry that from NOVA's own window",
    "temp.clean": "it deletes files and needs your typed yes, which MCP cannot carry",
    "ui.click": "it presses buttons in your apps, and risky ones need your typed yes, which MCP cannot carry",
    "ui.type": "it types into your apps as if you did, so only NOVA's own window may ask for it",
    "nova_os.note_delete": "it deletes a NOVA OS note and needs your typed yes, which MCP cannot carry",
    "nova_os.notes_clear": "it deletes every NOVA OS note and needs your typed yes, which MCP cannot carry",
    "nova_os.stop": "it shuts NOVA OS down and needs your typed yes, which MCP cannot carry",
}


@dataclass(frozen=True)
class RuntimeConfig:
    source_path: Path
    state_dir: Path
    model: ModelConfig
    conversation: ConversationConfig
    # N1: both optional. Without [router] every message is chat, as before.
    router: ModelConfig | None = None
    # N3b: optional. With it, NOVA acts only if both routers name the same action.
    second_router: ModelConfig | None = None
    desktop: DesktopConfig | None = None
    voice: VoiceConfig | None = None
    # N4d: off unless the owner turns it on.
    learning: LearningConfig = LearningConfig()
    # N6: without [mcp], --mcp refuses to start.
    mcp: McpConfig | None = None
    # N8b: without [agent], NOVA OS's apps answer fixed sentences only.
    agent: AgentConfig | None = None


# An application name the owner says or types: short, lower case, no spaces.
APP_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z")
# N7: a site web.open may open. https only; printable ASCII with no spaces,
# quotes or angle brackets; at most 300 characters.
SITE_URL = re.compile(r"(?=[\x21-\x7e]{9,300}\Z)https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[^\s\"'<>\\^`{|}]*)?")
SCHEMA_FILE_TOKEN = "{schema_file}"
MAX_TIMEOUT_SECONDS = 86_400


def _table(raw: object, name: str) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise ConfigError(f"[{name}] must be a TOML table")
    return raw


def _positive_int(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{name} must be a positive integer")
    return value


def load_config(path: Path) -> RuntimeConfig:
    """Load a configuration without expanding shell syntax or environment variables."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ConfigError(f"configuration not found: {path}") from error
    except UnicodeDecodeError as error:
        raise ConfigError(f"configuration is not UTF-8 text: {path}") from error
    except OSError as error:  # a folder, or a file the owner cannot read
        raise ConfigError(f"configuration cannot be read: {path}: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"invalid TOML in {path}: {error}") from error

    model_raw = _table(raw.get("model"), "model")
    conversation_raw = _table(raw.get("conversation"), "conversation")
    storage_raw = _table(raw.get("storage"), "storage")

    state_dir_raw = storage_raw.get("state_dir")
    if not isinstance(state_dir_raw, str) or not state_dir_raw:
        raise ConfigError("storage.state_dir must be a non-empty path")
    state_dir = (path.parent / state_dir_raw).resolve()

    router = None
    if "router" in raw:
        router = _model_config(_table(raw["router"], "router"), "router")
    second_router = None
    if "second_router" in raw:
        if router is None:
            raise ConfigError("[second_router] confirms what [router] answers; there is no [router]")
        second_router = _model_config(_table(raw["second_router"], "second_router"), "second_router")
    desktop = None
    if "desktop" in raw:
        desktop = _desktop_config(_table(raw["desktop"], "desktop"))
    voice = None
    if "voice" in raw:
        voice = _voice_config(_table(raw["voice"], "voice"))
    learning = LearningConfig()
    if "learning" in raw:
        learning = _learning_config(_table(raw["learning"], "learning"))
    mcp = None
    if "mcp" in raw:
        mcp = _mcp_config(_table(raw["mcp"], "mcp"))
    agent = None
    if "agent" in raw:
        agent = _agent_config(_table(raw["agent"], "agent"))

    return RuntimeConfig(
        source_path=path.resolve(),
        state_dir=state_dir,
        model=_model_config(model_raw, "model"),
        conversation=ConversationConfig(
            history_turns=_positive_int(conversation_raw.get("history_turns"), "conversation.history_turns"),
            memory_results=_positive_int(conversation_raw.get("memory_results"), "conversation.memory_results"),
        ),
        router=router,
        second_router=second_router,
        desktop=desktop,
        voice=voice,
        learning=learning,
        mcp=mcp,
        agent=agent,
    )


def _agent_config(table: dict[str, object]) -> AgentConfig:
    """[agent] takes [model]'s keys, plus max_steps (1 to 20, default 8)."""
    table = dict(table)
    max_steps = table.pop("max_steps", 8)
    if not isinstance(max_steps, int) or isinstance(max_steps, bool) or not 1 <= max_steps <= AGENT_MAX_STEPS:
        raise ConfigError(f"agent.max_steps must be a whole number from 1 to {AGENT_MAX_STEPS}")
    unknown = sorted(set(table) - {"command", "timeout_seconds", "max_output_chars", "use_stdin"})
    if unknown:
        raise ConfigError("[agent] has unknown key(s): " + ", ".join(unknown))
    return AgentConfig(model=_model_config(table, "agent"), max_steps=max_steps)


def _mcp_config(table: dict[str, object]) -> McpConfig:
    unknown = sorted(set(table) - {"tools"})
    if unknown:
        raise ConfigError("[mcp] has unknown key(s): " + ", ".join(unknown))
    tools = table.get("tools")
    if not isinstance(tools, list) or not tools or not all(isinstance(name, str) for name in tools):
        raise ConfigError("mcp.tools must be a non-empty list of capability names")
    if len(set(tools)) != len(tools):
        raise ConfigError("mcp.tools lists a capability twice")
    for name in tools:
        if name in NOT_FOR_MCP:
            raise ConfigError(f"mcp.tools cannot include {name}: {NOT_FOR_MCP[name]}")
        capability = CATALOGUE.get(name)
        if capability is None or capability.bridge != "desktop" or not capability.available_now:
            raise ConfigError(f"mcp.tools: {name!r} is not a desktop capability (see /capabilities)")
    return McpConfig(tools=tuple(tools))


def _learning_config(table: dict[str, object]) -> LearningConfig:
    unknown = sorted(set(table) - {"enabled", "trust_learned"})
    if unknown:
        raise ConfigError("[learning] has unknown key(s): " + ", ".join(unknown))
    values = {name: table.get(name, default) for name, default in (("enabled", False), ("trust_learned", True))}
    for name, value in values.items():
        if not isinstance(value, bool):
            raise ConfigError(f"learning.{name} must be true or false")
    return LearningConfig(**values)


def _program(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(part, str) and part for part in value):
        raise ConfigError(f"{name} must be a non-empty list of strings")
    if not Path(value[0]).is_absolute():
        raise ConfigError(f"{name}: the program must be an absolute path, not {value[0]!r}")
    return tuple(value)


def _voice_config(table: dict[str, object]) -> VoiceConfig:
    unknown = sorted(set(table) - {"listener", "speaker", "wake_words", "confirm_seconds"})
    if unknown:
        raise ConfigError("[voice] has unknown key(s): " + ", ".join(unknown))
    listener = _program(table.get("listener"), "voice.listener")
    speaker = _program(table["speaker"], "voice.speaker") if "speaker" in table else None
    wake_words = table.get("wake_words", ["nova", "hey nova", "ok nova", "okay nova", "hi nova"])
    if not isinstance(wake_words, list) or not wake_words or not all(isinstance(w, str) and w.strip() for w in wake_words):
        raise ConfigError("voice.wake_words must be a non-empty list of words")
    confirm_seconds = table.get("confirm_seconds", 30)
    if isinstance(confirm_seconds, bool) or not isinstance(confirm_seconds, int) or not 1 <= confirm_seconds <= 600:
        raise ConfigError("voice.confirm_seconds must be a whole number from 1 to 600")
    return VoiceConfig(listener=listener, speaker=speaker, wake_words=tuple(w.strip().lower() for w in wake_words),
                       confirm_seconds=confirm_seconds)


def _timeout(value: object, name: str) -> int:
    """A reply timeout: at most a day. Larger values overflow the wait for the reply."""
    seconds = _positive_int(value, name)
    if seconds > MAX_TIMEOUT_SECONDS:
        raise ConfigError(f"{name} must be at most {MAX_TIMEOUT_SECONDS} (one day)")
    return seconds


def _model_config(model_raw: dict[str, object], section: str) -> ModelConfig:
    """[model], [router] and [second_router] share one set of rules; messages name the section."""
    command_raw = model_raw.get("command")
    if not isinstance(command_raw, list) or not command_raw:
        raise ConfigError(f"{section}.command must be a non-empty list of strings")
    if not all(isinstance(part, str) and part for part in command_raw):
        raise ConfigError(f"{section}.command must contain only non-empty strings")
    command = tuple(command_raw)

    use_stdin = model_raw.get("use_stdin", True)
    if not isinstance(use_stdin, bool):
        raise ConfigError(f"{section}.use_stdin must be a boolean")

    if use_stdin:
        if "{prompt_file}" in command:
            raise ConfigError(f"{section}.command cannot contain {{prompt_file}} when use_stdin is true")
    else:
        if "{prompt_file}" not in command:
            raise ConfigError(
                f"{section}.command must contain a literal {{prompt_file}} argument when use_stdin is false"
            )
    if section not in ("router", "second_router") and SCHEMA_FILE_TOKEN in command:
        raise ConfigError(f"{section}.command cannot contain {SCHEMA_FILE_TOKEN}; only [router] uses it")

    return ModelConfig(
        command=command,
        timeout_seconds=_timeout(model_raw.get("timeout_seconds"), f"{section}.timeout_seconds"),
        max_output_chars=_positive_int(model_raw.get("max_output_chars"), f"{section}.max_output_chars"),
        use_stdin=use_stdin,
    )


def _desktop_config(table: dict[str, object]) -> DesktopConfig:
    """[desktop]: absolute paths only, nothing expanded, unknown keys refused."""
    unknown = sorted(set(table) - {"apps", "folders", "confirm_all_actions", "documents_folder", "spotify_search", "pc_control", "sites", "nova_os_image", "nova_os_qemu"})
    if unknown:
        raise ConfigError("[desktop] has unknown key(s): " + ", ".join(unknown))

    confirm_all = table.get("confirm_all_actions", True)
    if not isinstance(confirm_all, bool):
        raise ConfigError("desktop.confirm_all_actions must be a boolean")

    folders_raw = table.get("folders", [])
    if not isinstance(folders_raw, list) or not all(isinstance(item, str) and item for item in folders_raw):
        raise ConfigError("desktop.folders must be a list of non-empty paths")
    folders = []
    for item in folders_raw:
        folder = Path(item)
        if not folder.is_absolute():
            raise ConfigError(f"desktop.folders: {item} is not an absolute path")
        if folder.parent == folder:
            raise ConfigError(f"desktop.folders: {item} is a whole drive or filesystem root; list a folder")
        if not folder.is_dir():
            raise ConfigError(f"desktop.folders: {item} is not an existing folder")
        folders.append(folder)

    apps_raw = _table(table.get("apps", {}), "desktop.apps")
    apps: dict[str, tuple[str, ...]] = {}
    for name, argv in apps_raw.items():
        if not APP_NAME.match(name):
            raise ConfigError(
                f"desktop.apps: {name!r} must be 1-32 lower-case letters, digits, '-' or '_'"
            )
        if not isinstance(argv, list) or not argv or not all(isinstance(part, str) and part for part in argv):
            raise ConfigError(f"desktop.apps.{name} must be a non-empty list of strings")
        if not Path(argv[0]).is_absolute():
            raise ConfigError(f"desktop.apps.{name}: the program must be an absolute path, not {argv[0]!r}")
        apps[name] = tuple(argv)

    documents_folder = None
    if "documents_folder" in table:
        raw = table["documents_folder"]
        if not isinstance(raw, str) or not raw or not Path(raw).is_absolute():
            raise ConfigError("desktop.documents_folder must be an absolute path")
        documents_folder = Path(raw)
        if documents_folder.parent == documents_folder or not documents_folder.is_dir():
            raise ConfigError(f"desktop.documents_folder: {raw} is not an existing folder below a drive root")
    spotify_search = table.get("spotify_search", False)
    if not isinstance(spotify_search, bool):
        raise ConfigError("desktop.spotify_search must be a boolean")
    pc_control = table.get("pc_control", False)
    if not isinstance(pc_control, bool):
        raise ConfigError("desktop.pc_control must be a boolean")
    sites_raw = _table(table.get("sites", {}), "desktop.sites")
    sites: dict[str, str] = {}
    for name, url in sites_raw.items():
        if not APP_NAME.match(name):
            raise ConfigError(f"desktop.sites: {name!r} must be 1-32 lower-case letters, digits, '-' or '_'")
        if not isinstance(url, str) or not SITE_URL.fullmatch(url):
            raise ConfigError(
                f"desktop.sites.{name} must be an https:// address of at most 300 characters with no spaces"
            )
        sites[name] = url

    nova_os_image = None
    if "nova_os_image" in table:
        raw = table["nova_os_image"]
        if not isinstance(raw, str) or not raw or not Path(raw).is_absolute():
            raise ConfigError("desktop.nova_os_image must be an absolute path to NOVA OS's disk (build/nova.hdd)")
        nova_os_image = Path(raw)
    nova_os_qemu = None
    if "nova_os_qemu" in table:
        raw = table["nova_os_qemu"]
        if not isinstance(raw, str) or not raw or not Path(raw).is_absolute():
            raise ConfigError("desktop.nova_os_qemu must be the absolute path of qemu-system-x86_64")
        nova_os_qemu = raw

    return DesktopConfig(
        apps=apps,
        folders=tuple(folders),
        confirm_all_actions=confirm_all,
        documents_folder=documents_folder,
        spotify_search=spotify_search,
        pc_control=pc_control,
        sites=MappingProxyType(sites),
        nova_os_image=nova_os_image,
        nova_os_qemu=nova_os_qemu,
    )
