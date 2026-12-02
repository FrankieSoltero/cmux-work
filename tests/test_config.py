import json
import os
from pathlib import Path

import pytest

from cmuxwork import cmux, config

DEFAULT_HANDOFF = (
    "Write a handoff so a fresh session can continue this work: create or update HANDOFF.md"
    " at the top of the folder this session was started in, covering the goal and current"
    " task, the status and exactly where the work stopped, the decisions made and why,"
    " numbered next steps, the files involved with line references, gotchas, open"
    " questions, and the commands to resume and verify. Do nothing else."
)

ENV_FUNCS = [
    ("CMUX_WORK_CODE_ROOT", config.code_root),
    ("CMUX_WORK_STATE_FILE", config.state_file),
    ("CMUX_WORK_CLAUDE_PROJECTS", config.claude_projects_dir),
    ("CMUX_WORK_CMUXTERM_DIR", config.cmuxterm_dir),
    ("CMUX_BUNDLED_CLI_PATH", config.cmux_bin),
    ("CMUX_WORK_CONFIG_FILE", config.config_file),
]


@pytest.mark.parametrize("var,func", ENV_FUNCS)
def test_env_override_applies_on_next_call(monkeypatch, var, func):
    monkeypatch.setenv(var, "/tmp/x")
    assert func() == Path("/tmp/x")
    monkeypatch.setenv(var, "/tmp/y")
    assert func() == Path("/tmp/y")


def test_defaults(monkeypatch):
    for var, _ in ENV_FUNCS:
        monkeypatch.delenv(var, raising=False)
    home = Path.home()
    assert config.code_root() == home / "Desktop/Code"
    assert config.state_file() == home / ".config/cmux-work/projects.json"
    assert config.claude_projects_dir() == home / ".claude/projects"
    assert config.cmuxterm_dir() == home / ".cmuxterm"
    assert config.config_file() == home / ".config/cmux-work/config.json"


def test_cmux_bin_uses_path_lookup_then_fallback(monkeypatch):
    monkeypatch.delenv("CMUX_BUNDLED_CLI_PATH", raising=False)
    monkeypatch.setattr(config.shutil, "which", lambda name: "/opt/bin/cmux")
    assert config.cmux_bin() == Path("/opt/bin/cmux")
    monkeypatch.setattr(config.shutil, "which", lambda name: None)
    assert config.cmux_bin() == Path("/Applications/cmux.app/Contents/Resources/bin/cmux")


def test_constants():
    assert config.STALE_SECONDS == 259200
    assert config.STUCK_SHELL_SECONDS == 86400
    assert config.WATCH_INTERVAL_SECONDS == 10
    assert config.HANDOFF_TIMEOUT_SECONDS == 600
    assert config.IDLE_WAIT_TIMEOUT_SECONDS == 1800
    assert config.EXIT_WAIT_SECONDS == 30
    assert config.POLL_INTERVAL_SECONDS == 5
    assert config.HOME_WORKSPACE == "Home"
    assert config.DEFAULT_HANDOFF_COMMAND == DEFAULT_HANDOFF
    assert not hasattr(config, "HANDOFF_COMMAND")
    assert config.EXIT_COMMAND == "/exit"
    assert (config.EXIT_OK, config.EXIT_FAIL, config.EXIT_USAGE, config.EXIT_BLOCKED) == (0, 1, 2, 3)


def test_master_constants():
    assert config.WATCH_EVENTS_INTERVAL_SECONDS == 10
    assert config.MASTER_NAME_PREFIX == "home-master"
    assert config.PROJECT_INSTRUCTION_FILE == "project-session.md"
    assert config.MASTER_INSTRUCTION_FILE == "master.md"
    assert config.MASTER_SETTINGS_FILE == "master-settings.json"


def test_master_folder_default(monkeypatch):
    monkeypatch.delenv("CMUX_WORK_MASTER_DIR", raising=False)
    assert config.master_dir() == Path.home() / ".config" / "cmux-work" / "home-master"


def test_master_folder_override(monkeypatch):
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", "/tmp/x")
    assert config.master_dir() == Path("/tmp/x")
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", "/tmp/y")
    assert config.master_dir() == Path("/tmp/y")


def test_master_folder_default_resolved_on_every_call(monkeypatch, tmp_path):
    monkeypatch.delenv("CMUX_WORK_MASTER_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "other-home"))
    assert config.master_dir() == tmp_path / "other-home" / ".config" / "cmux-work" / "home-master"


def test_folder_name_gives_the_prefix(monkeypatch):
    monkeypatch.delenv("CMUX_WORK_MASTER_DIR", raising=False)
    assert config.master_dir().name.startswith(config.MASTER_NAME_PREFIX)


def test_prompts_folder_holds_the_three_files():
    folder = config.prompts_dir()
    assert folder.is_dir()
    for name in (config.PROJECT_INSTRUCTION_FILE, config.MASTER_INSTRUCTION_FILE, config.MASTER_SETTINGS_FILE):
        assert (folder / name).is_file(), name


def test_prompts_folder_is_the_packages_real_prompts_dir():
    package_dir = Path(config.__file__).resolve().parent
    assert config.prompts_dir() == package_dir / "prompts"
    assert config.prompts_dir().is_absolute()


def test_prompts_folder_found_through_a_symlinked_package(monkeypatch, tmp_path):
    # A launcher reached through a symlink imports the package through that
    # link; the prompts folder must still be the real one.
    real_package = Path(config.__file__).resolve().parent
    link = tmp_path / "linked-cmuxwork"
    link.symlink_to(real_package, target_is_directory=True)
    monkeypatch.setattr(config, "__file__", str(link / "config.py"))
    assert config.prompts_dir() == real_package / "prompts"
    assert not config.prompts_dir().is_relative_to(tmp_path)


# --- the config file -------------------------------------------------------------

SHOWN = "~/conf/config.json"
INVALID_HANDOFF_MESSAGE = (
    f"handoff_command in {SHOWN} must be one line of printable text with no backslash"
    " (at most 2000 characters)"
)
CODE_ROOT_WARNING = f"cmux-work: ignoring code_root in {SHOWN}: not an absolute path\n"


@pytest.fixture(autouse=True)
def fresh_warnings():
    """Each test starts as a new process would: no config warning printed yet."""
    config._warned.clear()
    yield
    config._warned.clear()


@pytest.fixture
def config_path(monkeypatch) -> Path:
    """The config file's path (inside the isolated home, shown as `SHOWN`); not written yet."""
    path = Path.home() / "conf" / "config.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setenv("CMUX_WORK_CONFIG_FILE", str(path))
    monkeypatch.delenv("CMUX_WORK_CODE_ROOT", raising=False)
    return path


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value))


def test_config_file_empty_env_uses_the_default(monkeypatch):
    monkeypatch.setenv("CMUX_WORK_CONFIG_FILE", "")
    assert config.config_file() == Path.home() / ".config/cmux-work/config.json"


def test_no_file_gives_defaults_and_prints_nothing(config_path, capsys):
    assert config.load_config() == {}
    assert config.code_root() == Path.home() / "Desktop/Code"
    assert config.handoff_command() == config.DEFAULT_HANDOFF_COMMAND
    assert capsys.readouterr() == ("", "")


def test_no_file_with_env_code_root(config_path, monkeypatch):
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", "/a")
    assert config.code_root() == Path("/a")


def test_default_location_is_read(monkeypatch):
    monkeypatch.delenv("CMUX_WORK_CONFIG_FILE")
    monkeypatch.delenv("CMUX_WORK_CODE_ROOT")
    path = Path.home() / ".config/cmux-work/config.json"
    path.parent.mkdir(parents=True)
    write_json(path, {"handoff_command": "/my:handoff"})
    assert config.handoff_command() == "/my:handoff"


def test_valid_file(config_path, capsys):
    write_json(config_path, {"code_root": "~/src", "handoff_command": "/my:handoff"})
    assert config.load_config() == {"code_root": "~/src", "handoff_command": "/my:handoff"}
    assert config.code_root() == Path.home() / "src"
    assert config.handoff_command() == "/my:handoff"
    assert capsys.readouterr() == ("", "")


def test_absolute_code_root_from_the_file(config_path):
    write_json(config_path, {"code_root": "/b"})
    assert config.code_root() == Path("/b")


def test_env_code_root_wins_over_the_file(config_path, monkeypatch):
    write_json(config_path, {"code_root": "/b"})
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", "/a")
    assert config.code_root() == Path("/a")


def test_empty_env_code_root_falls_back_to_the_file(config_path, monkeypatch):
    write_json(config_path, {"code_root": "/b"})
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", "")
    assert config.code_root() == Path("/b")


def test_file_is_read_on_every_call(config_path):
    write_json(config_path, {"code_root": "/b", "handoff_command": "/one"})
    assert (config.code_root(), config.handoff_command()) == (Path("/b"), "/one")
    write_json(config_path, {"code_root": "/c", "handoff_command": "/two"})
    assert (config.code_root(), config.handoff_command()) == (Path("/c"), "/two")


def test_unknown_keys_are_ignored_without_warning(config_path, capsys):
    write_json(config_path, {"theme": "dark", "nested": {"x": [1]}, "code_root": "/b"})
    assert config.code_root() == Path("/b")
    assert config.handoff_command() == config.DEFAULT_HANDOFF_COMMAND
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "content,reason",
    [
        (b"{not json", "not valid JSON"),
        (b"", "not valid JSON"),
        (b'{"handoff_command": "/my:handoff",}', "not valid JSON"),
        (b'{"code_root": "\xff"}', "not valid JSON"),
        (b"[" * 60000, "not valid JSON"),
        (b'["/my:handoff"]', "not a JSON object"),
        (b'"/my:handoff"', "not a JSON object"),
        (b"null", "not a JSON object"),
        (b'{"code_root": "/b", "pad": "' + b"x" * 65536 + b'"}', "larger than 65536 bytes"),
    ],
    ids=["broken", "empty", "trailing-comma", "bad-utf8", "deep-nesting", "list", "string",
         "null", "too-large"],
)
def test_malformed_file_is_ignored_with_one_warning(config_path, capsys, content, reason):
    config_path.write_bytes(content)
    assert config.load_config() == {}
    assert config.code_root() == Path.home() / "Desktop/Code"
    assert config.handoff_command() == config.DEFAULT_HANDOFF_COMMAND
    assert capsys.readouterr() == ("", f"cmux-work: ignoring {SHOWN}: {reason}\n")


def test_file_of_exactly_65536_bytes_is_read(config_path, capsys):
    head = b'{"code_root": "/b", "pad": "'
    tail = b'"}'
    config_path.write_bytes(head + b"x" * (65536 - len(head) - len(tail)) + tail)
    assert config_path.stat().st_size == 65536
    assert config.code_root() == Path("/b")
    assert capsys.readouterr().err == ""


def test_directory_cannot_be_read(config_path, capsys):
    config_path.mkdir()
    assert config.load_config() == {}
    assert capsys.readouterr().err == f"cmux-work: ignoring {SHOWN}: cannot be read\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_unreadable_file_cannot_be_read(config_path, capsys):
    write_json(config_path, {"handoff_command": "/my:handoff"})
    config_path.chmod(0)
    try:
        assert config.load_config() == {}
        assert config.handoff_command() == config.DEFAULT_HANDOFF_COMMAND
    finally:
        config_path.chmod(0o600)
    assert capsys.readouterr().err == f"cmux-work: ignoring {SHOWN}: cannot be read\n"


def test_fifo_is_not_waited_on(config_path, capsys):
    # Opening a FIFO for reading would block until a writer comes; it must not.
    os.mkfifo(config_path)
    assert config.load_config() == {}
    assert capsys.readouterr().err == f"cmux-work: ignoring {SHOWN}: cannot be read\n"


def test_warning_is_printed_once_per_process(config_path, capsys):
    config_path.write_text("{broken")
    for _ in range(3):
        assert config.load_config() == {}
        config.code_root()
        config.handoff_command()
    assert capsys.readouterr().err == f"cmux-work: ignoring {SHOWN}: not valid JSON\n"


def test_each_distinct_warning_is_printed_once(config_path, capsys):
    config_path.write_text("{broken")
    config.load_config()
    write_json(config_path, {"code_root": "src"})
    config.code_root()
    config.code_root()
    config_path.write_text("{broken")
    config.load_config()
    assert capsys.readouterr().err == (
        f"cmux-work: ignoring {SHOWN}: not valid JSON\n" + CODE_ROOT_WARNING)


def test_warning_shows_a_path_outside_home_as_it_is(monkeypatch, tmp_path, capsys):
    path = tmp_path / "outside" / "config.json"
    path.parent.mkdir()
    path.write_text("[]")
    monkeypatch.setenv("CMUX_WORK_CONFIG_FILE", str(path))
    assert not path.is_relative_to(Path.home())
    assert config.load_config() == {}
    assert capsys.readouterr().err == f"cmux-work: ignoring {path}: not a JSON object\n"


@pytest.mark.parametrize(
    "value", [7, "", "src", "~nosuch-user-xyz/src", None, ["/b"], {"path": "/b"}, True],
    ids=["number", "empty", "relative", "unknown-user", "null", "list", "object", "bool"],
)
def test_invalid_code_root_is_ignored_with_a_warning(config_path, capsys, value):
    write_json(config_path, {"code_root": value, "handoff_command": "/my:handoff"})
    assert config.code_root() == Path.home() / "Desktop/Code"
    assert config.code_root() == Path.home() / "Desktop/Code"
    # The rest of the file still applies.
    assert config.handoff_command() == "/my:handoff"
    assert capsys.readouterr() == ("", CODE_ROOT_WARNING)


def test_invalid_code_root_is_not_read_when_the_env_is_set(config_path, monkeypatch, capsys):
    write_json(config_path, {"code_root": "src"})
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", "/a")
    assert config.code_root() == Path("/a")
    assert capsys.readouterr().err == ""


def test_handoff_command_surrounding_spaces_are_stripped(config_path):
    write_json(config_path, {"handoff_command": "  /my:handoff  "})
    assert config.handoff_command() == "/my:handoff"


def test_handoff_command_of_2000_characters_is_kept(config_path):
    write_json(config_path, {"handoff_command": "x" * 2000})
    assert config.handoff_command() == "x" * 2000


@pytest.mark.parametrize(
    "value",
    [7, None, True, ["/my:handoff"], "", "   ", "a\nb", "/my:handoff\n", "a\tb", "a\x1b[2Jb",
     "a\x7fb", "a\x00b", "a\rb", "x" * 2001],
    ids=["number", "null", "bool", "list", "empty", "spaces", "newline", "trailing-newline",
         "tab", "escape", "delete", "nul", "carriage-return", "too-long"],
)
def test_invalid_handoff_command_raises(config_path, capsys, value):
    write_json(config_path, {"handoff_command": value})
    with pytest.raises(config.ConfigError) as caught:
        config.handoff_command()
    assert str(caught.value) == INVALID_HANDOFF_MESSAGE
    assert capsys.readouterr() == ("", "")


def test_config_error_is_a_value_error():
    assert issubclass(config.ConfigError, ValueError)


def test_config_error_shows_a_path_outside_home_as_it_is(monkeypatch, tmp_path):
    path = tmp_path / "outside.json"
    write_json(path, {"handoff_command": ""})
    monkeypatch.setenv("CMUX_WORK_CONFIG_FILE", str(path))
    with pytest.raises(config.ConfigError) as caught:
        config.handoff_command()
    assert str(caught.value) == (
        f"handoff_command in {path} must be one line of printable text with no backslash"
        " (at most 2000 characters)")


def test_default_handoff_command_is_one_valid_line():
    text = config.DEFAULT_HANDOFF_COMMAND
    assert text == text.strip()
    assert all(32 <= ord(ch) != 127 for ch in text)
    assert len(text) <= 2000


@pytest.mark.parametrize("char", ["\u0080", "\u009b", "\u009f", " ", " "],
                         ids=["u0080", "u009b-csi", "u009f", "line-separator", "paragraph-separator"])
@pytest.mark.parametrize("where", ["inside", "at-end"])
def test_c1_controls_and_unicode_separators_are_refused(config_path, char, where):
    value = f"/my:{char}handoff" if where == "inside" else f"/my:handoff{char}"
    write_json(config_path, {"handoff_command": value})
    with pytest.raises(config.ConfigError) as caught:
        config.handoff_command()
    assert str(caught.value) == INVALID_HANDOFF_MESSAGE


@pytest.mark.parametrize("value", ["/my:handoff\n", "/my:handoff\t", "\n/my:handoff", " /my:handoff  "],
                         ids=["trailing-newline", "trailing-tab", "leading-newline", "separator-under-spaces"])
def test_characters_strip_would_remove_are_refused_not_trimmed(config_path, value):
    write_json(config_path, {"handoff_command": value})
    with pytest.raises(config.ConfigError):
        config.handoff_command()


@pytest.mark.parametrize("value", ["/mi:traspaso é", "/mi:traspaso é ñ", "/xé中文"],
                         ids=["accent", "accent-and-tilde", "cjk"])
def test_ordinary_non_ascii_text_is_accepted(config_path, value):
    write_json(config_path, {"handoff_command": value})
    assert config.handoff_command() == value


def test_surrounding_plain_spaces_are_stripped_and_accepted(config_path):
    write_json(config_path, {"handoff_command": "   /mi:traspaso é   "})
    assert config.handoff_command() == "/mi:traspaso é"


# --- D17: the handoff command must be typeable ------------------------------------

@pytest.mark.parametrize(
    "value",
    ["\\my:handoff", "/my:\\handoff", "/my:handoff\\", "/mi:traspaso\u00a0ahora",
     "/my:\u200bhandoff", "\ufeff/my:handoff"],
    ids=["backslash-start", "backslash-inside", "backslash-end", "no-break-space-inside",
         "zero-width-space-inside", "bom-at-start"],
)
def test_untypeable_handoff_command_is_refused(config_path, capsys, value):
    write_json(config_path, {"handoff_command": value})
    with pytest.raises(config.ConfigError) as caught:
        config.handoff_command()
    assert str(caught.value) == INVALID_HANDOFF_MESSAGE
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "text,expected",
    [("/my:handoff", True), ("/mi:traspaso \xe9 \xf1", True), ("", False), ("a\\b", False),
     ("a\nb", False), ("a\u00a0b", False), ("a\u200bb", False), ("\ufeffa", False),
     ("a\x1bb", False), ("a\u2028b", False)],
)
def test_typeable(text, expected):
    assert config.typeable(text) is expected


def test_default_handoff_command_is_typeable():
    assert config.typeable(config.DEFAULT_HANDOFF_COMMAND)


SAMPLES = [
    "/my:handoff", "  /my:handoff  ", "/mi:traspaso \xe9 \xf1", "/x\xe9\u4e2d\u6587", "x" * 2000,
    "", "   ", "a\\b", "a\nb", "a\tb", "a\x1b[2Jb", "a\x7fb", "a\u009bb", "a\u2028b",
    "a\u2029b", "a\u00a0b", "a\u200bb", "\ufeffa", "a\u202eb", "a\u3000b", "a\u00adb",
]


@pytest.mark.parametrize("value", SAMPLES)
def test_an_accepted_handoff_command_is_one_send_text_would_type(config_path, monkeypatch, value):
    # The config check and the typing guard must agree (D17): anything the
    # config accepts passes `cmux.send_text`'s guard. cmux itself is faked.
    sent = []
    monkeypatch.setattr(cmux, "_workspace_ref_of_surface", lambda ref: "workspace:1")
    monkeypatch.setattr(cmux, "run", lambda args, **kwargs: sent.append(args) or "")
    write_json(config_path, {"handoff_command": value})
    try:
        text = config.handoff_command()
    except config.ConfigError:
        return
    cmux.send_text("surface:1", text)
    assert sent == [["send", "--workspace", "workspace:1", "--surface", "surface:1", "--", text]]
