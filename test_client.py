"""Tests for the fleet client.

Run: `python3 -m pytest test_client.py`

The point of these is the **platform-specific and lossy** parts — path handling
and cwd recovery — which are pure functions precisely so every platform can be
covered from one machine. The transport is thin enough not to need mocking; the
server side is tested in the brain's own suite.
"""
from __future__ import annotations

import hashlib
import base64
import json
from pathlib import Path

import cassandra_client as client


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---- platform --------------------------------------------------------------

def test_transcript_root_on_every_platform() -> None:
    home = Path("/somewhere/home")
    for system in ("darwin", "linux", "win32"):
        assert client.transcript_root(system, home) == home / ".claude" / "projects"


# ---- cwd recovery ----------------------------------------------------------

def test_decode_cwd_is_lossy_which_is_why_it_is_a_fallback() -> None:
    """Claude Code escapes separators to dashes, so a directory whose own name
    contains a dash is indistinguishable from a nested path. Real examples that
    would misroute: `Project-Frontier`, `cassandra-system`, `Marketing Project`."""
    assert client.decode_cwd("-Users-wes-dev") == "/Users/wes/dev"
    assert client.decode_cwd("-Users-wes-Desktop-Project-Frontier") != \
        "/Users/wes/Desktop/Project-Frontier"
    assert client.decode_cwd("plain") == "plain"


def test_read_cwd_prefers_the_transcript() -> None:
    data = (b'{"type":"mode","sessionId":"x"}\n'
            b'{"type":"user","cwd":"/Users/wes/Desktop/Project-Frontier"}\n')
    assert client.read_cwd(data, "-Users-wes-Desktop-Project-Frontier") == \
        "/Users/wes/Desktop/Project-Frontier"


def test_read_cwd_handles_a_path_with_spaces() -> None:
    data = b'{"cwd":"/Users/wes/Desktop/Marketing Project"}\n'
    assert client.read_cwd(data, "-Users-wes-Desktop-Marketing-Project") == \
        "/Users/wes/Desktop/Marketing Project"


def test_read_cwd_falls_back_when_the_transcript_has_none() -> None:
    assert client.read_cwd(b'{"type":"mode"}\n', "-Users-wes-dev") == "/Users/wes/dev"


def test_read_cwd_skips_corrupt_lines() -> None:
    assert client.read_cwd(b'{ not json\n{"cwd":"/a/b"}\n', "-x") == "/a/b"


def test_read_cwd_on_an_empty_file() -> None:
    assert client.read_cwd(b"", "-Users-wes-dev") == "/Users/wes/dev"


# ---- discovery -------------------------------------------------------------

def test_local_sessions_finds_transcripts_and_skips_sidecars(tmp_path: Path) -> None:
    folder = tmp_path / "-Users-wes-dev-mygame"
    folder.mkdir()
    body = b'{"cwd":"/Users/wes/dev/mygame"}\n'
    (folder / "aaaa-1111.jsonl").write_bytes(body)
    (folder / "aaaa-1111.ccr-tip.json").write_bytes(b"{}")   # not a conversation

    found = client.local_sessions(tmp_path)
    assert len(found) == 1
    assert found[0]["session_id"] == "aaaa-1111"
    assert found[0]["cwd"] == "/Users/wes/dev/mygame"
    assert found[0]["hash"] == sha256(body)
    assert found[0]["bytes"] == len(body)


def test_local_sessions_across_several_directories(tmp_path: Path) -> None:
    for name, cwd in [("-a-one", "/a/one"), ("-a-two", "/a/two")]:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "s.jsonl").write_bytes(json.dumps({"cwd": cwd}).encode() + b"\n")
    assert sorted(s["cwd"] for s in client.local_sessions(tmp_path)) == ["/a/one", "/a/two"]


def test_local_sessions_when_nothing_is_installed(tmp_path: Path) -> None:
    assert client.local_sessions(tmp_path / "no-claude-here") == []


# ---- rollback watchdog -----------------------------------------------------

def test_a_healthy_heartbeat_promotes_a_pending_version(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(client, "CONFIG", tmp_path / "client.json")
    cfg = {"pending_sha": "b" * 40, "last_good_sha": "a" * 40}
    client.save_config(cfg)

    assert client.confirm_or_rollback(dict(cfg), healthy=True) is False
    after = client.load_config()
    assert after["last_good_sha"] == "b" * 40
    assert "pending_sha" not in after


def test_failures_accumulate_before_rolling_back(tmp_path: Path, monkeypatch) -> None:
    """One missed heartbeat is a flaky network, not a bad build."""
    monkeypatch.setattr(client, "CONFIG", tmp_path / "client.json")
    client.save_config({"pending_sha": "b" * 40, "last_good_sha": "a" * 40})

    assert client.confirm_or_rollback(client.load_config(), healthy=False) is False
    assert client.load_config()["pending_failures"] == 1


def test_nothing_happens_without_a_pending_version(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(client, "CONFIG", tmp_path / "client.json")
    client.save_config({"last_good_sha": "a" * 40})
    assert client.confirm_or_rollback(client.load_config(), healthy=False) is False


# ---- config ----------------------------------------------------------------

def test_config_is_written_private(tmp_path: Path, monkeypatch) -> None:
    """It holds a bearer token — the one file here worth protecting."""
    monkeypatch.setattr(client, "CONFIG", tmp_path / "nested" / "client.json")
    client.save_config({"token": "secret"})
    assert (client.CONFIG.stat().st_mode & 0o777) == 0o600


def test_a_corrupt_config_reads_as_empty(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(client, "CONFIG", tmp_path / "client.json")
    client.CONFIG.write_text("{ not json")
    assert client.load_config() == {}


# ---- exclusions ------------------------------------------------------------

def test_excluded_directories_are_skipped(tmp_path: Path) -> None:
    """Sessions that are computer tasks rather than project work never leave
    the machine at all."""
    for name, cwd in [("-a-work", "/a/work"), ("-a-scratch", "/a/scratch")]:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "s.jsonl").write_bytes(json.dumps({"cwd": cwd}).encode() + b"\n")

    assert len(client.local_sessions(tmp_path)) == 2
    kept = client.local_sessions(tmp_path, exclude=["/a/scratch"])
    assert [s["cwd"] for s in kept] == ["/a/work"]


def test_exclusion_covers_subdirectories() -> None:
    assert client.is_excluded("/a/scratch/deep", ["/a/scratch"])
    assert not client.is_excluded("/a/scratch-other", ["/a/scratch"])


def test_no_exclusions_excludes_nothing() -> None:
    assert not client.is_excluded("/anything", [])
    assert not client.is_excluded("/anything", None)


# ---- the sync command ------------------------------------------------------
# cmd_sync had no test, which is how a call site got an argument its signature
# did not accept and reached a real machine as a NameError.

def _stub_server(monkeypatch, tmp_path, want, calls):
    monkeypatch.setattr(client, "CONFIG", tmp_path / "client.json")
    client.save_config({"server": "http://x", "token": "t", "machine_id": "m"})
    monkeypatch.setattr(client, "transcript_root",
                        lambda system, home: tmp_path / "projects")

    def fake_post(cfg, path, body, **kw):
        calls.append((path, body))
        if path.endswith("/heartbeat"):
            return {"want_sha": "main", "config": {"exclude": ["/a/scratch"]}}
        if path.endswith("/check"):
            return {"want": want}
        return {"project": "p"}

    monkeypatch.setattr(client, "post", fake_post)


def _make_transcript(tmp_path, name, cwd, session_id) -> None:
    folder = tmp_path / "projects" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{session_id}.jsonl").write_bytes(
        json.dumps({"cwd": cwd}).encode() + b"\n")


def test_sync_uploads_what_the_server_wants(tmp_path, monkeypatch) -> None:
    calls: list = []
    _make_transcript(tmp_path, "-a-work", "/a/work", "aaaa-1111")
    _stub_server(monkeypatch, tmp_path, ["aaaa-1111"], calls)

    assert client.cmd_sync(object()) == 1
    assert any(p.endswith("/upload") for p, _ in calls)


def test_sync_skips_what_the_server_already_has(tmp_path, monkeypatch) -> None:
    calls: list = []
    _make_transcript(tmp_path, "-a-work", "/a/work", "aaaa-1111")
    _stub_server(monkeypatch, tmp_path, [], calls)

    assert client.cmd_sync(object()) == 0
    assert not any(p.endswith("/upload") for p, _ in calls)


def test_a_bare_sync_fetches_the_exclusion_list_itself(tmp_path, monkeypatch) -> None:
    """`watch` passes exclusions in from its heartbeat; a bare `sync` has not
    spoken to the server yet and must not upload excluded directories."""
    calls: list = []
    _make_transcript(tmp_path, "-a-scratch", "/a/scratch", "aaaa-1111")
    _stub_server(monkeypatch, tmp_path, ["aaaa-1111"], calls)

    client.cmd_sync(object())
    assert any(p.endswith("/heartbeat") for p, _ in calls), "did not ask for exclusions"
    assert not any(p.endswith("/upload") for p, _ in calls), "uploaded an excluded directory"


def test_watch_passes_its_own_exclusions_through(tmp_path, monkeypatch) -> None:
    calls: list = []
    _make_transcript(tmp_path, "-a-work", "/a/work", "aaaa-1111")
    _stub_server(monkeypatch, tmp_path, ["aaaa-1111"], calls)

    client.cmd_sync(object(), exclude=["/a/work"])
    assert not any(p.endswith("/heartbeat") for p, _ in calls), "asked twice"
    assert not any(p.endswith("/upload") for p, _ in calls)


def test_an_exact_exclusion_does_not_swallow_the_tree() -> None:
    """A home directory is the parent of every project; excluding it
    recursively silences the machine."""
    assert client.is_excluded("/var/home/wes", [], ["/var/home/wes"])
    assert not client.is_excluded("/var/home/wes/Desktop/Game", [], ["/var/home/wes"])
    assert client.is_excluded("/var/home/wes/Desktop/Game", ["/var/home/wes"], [])


# ---- the repo marker --------------------------------------------------------
# `.claude/cassandra.json` is what makes routing survive a folder rename and a
# clone onto another machine. It is committed, so it travels with the repo.

def test_marker_is_found_from_the_repo_root(tmp_path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/cassandra.json").write_text('{"id": "prj-abc", "slug": "demo"}')
    assert client.read_marker(str(tmp_path)) == "prj-abc"


def test_marker_is_found_from_a_subdirectory(tmp_path) -> None:
    """A session started in `engine-core/` belongs to the repo above it, and the
    transcript records the deepest directory — so this has to walk up."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/cassandra.json").write_text('{"id": "prj-abc"}')
    deep = tmp_path / "engine-core" / "src"
    deep.mkdir(parents=True)
    assert client.read_marker(str(deep)) == "prj-abc"


def test_no_marker_is_not_an_error(tmp_path) -> None:
    # Unmarked repos fall back to path routing rather than failing to sync.
    assert client.read_marker(str(tmp_path)) is None
    assert client.read_marker("/does/not/exist") is None


def test_a_corrupt_marker_is_ignored(tmp_path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/cassandra.json").write_text("{not json")
    assert client.read_marker(str(tmp_path)) is None


def test_a_marker_without_an_id_is_ignored(tmp_path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/cassandra.json").write_text('{"slug": "demo"}')
    assert client.read_marker(str(tmp_path)) is None


def test_one_failing_upload_does_not_stop_the_rest(tmp_path, monkeypatch) -> None:
    """The bazzite outage: the first file the server refused ended the pass."""
    calls: list = []
    _make_transcript(tmp_path, "-a-work", "/a/work", "aaaa-1111")
    _make_transcript(tmp_path, "-a-work", "/a/work", "bbbb-2222")
    _stub_server(monkeypatch, tmp_path, ["aaaa-1111", "bbbb-2222"], calls)
    stub = client.post

    def refuse_the_first(cfg, path, body, **kw):
        if path.endswith("/upload") and body["session_id"] == "aaaa-1111":
            calls.append((path, body))
            raise SystemExit("/api/fleet/sync/upload failed: HTTP 400 too large")
        return stub(cfg, path, body, **kw)

    monkeypatch.setattr(client, "post", refuse_the_first)
    assert client.cmd_sync(object(), exclude=[]) == 1
    assert [b["session_id"] for p, b in calls if p.endswith("/upload")] == ["aaaa-1111", "bbbb-2222"]
    assert client.LAST_SYNC["sent"] == 1
    assert client.LAST_SYNC["failed"][0]["session_id"] == "aaaa-1111"


def test_two_folder_copies_of_one_session_are_both_offered_and_sent(tmp_path, monkeypatch) -> None:
    calls: list = []
    _make_transcript(tmp_path, "-a-old", "/a/old", "aaaa-1111")
    _make_transcript(tmp_path, "-a-new", "/a/new", "aaaa-1111")
    _stub_server(monkeypatch, tmp_path, [], calls)
    stub = client.post

    def want_both(cfg, path, body, **kw):
        if path.endswith("/check"):
            calls.append((path, body))
            return {"want": ["aaaa-1111"],
                    "want_files": [{"session_id": "aaaa-1111", "dirname": "-a-old"},
                                   {"session_id": "aaaa-1111", "dirname": "-a-new"}]}
        return stub(cfg, path, body, **kw)

    monkeypatch.setattr(client, "post", want_both)
    assert client.cmd_sync(object(), exclude=[]) == 2
    offered = next(b for p, b in calls if p.endswith("/check"))["files"]
    assert sorted(f["dirname"] for f in offered) == ["-a-new", "-a-old"]
    assert sorted(b["dirname"] for p, b in calls if p.endswith("/upload")) == ["-a-new", "-a-old"]


def test_the_last_sync_rides_on_the_heartbeat(tmp_path, monkeypatch) -> None:
    calls: list = []
    _stub_server(monkeypatch, tmp_path, [], calls)
    monkeypatch.setattr(client, "LAST_SYNC", {"at": "t", "offered": 3, "sent": 0, "failed": []})
    client.try_heartbeat(client.load_config())
    beat = next(b for p, b in calls if p.endswith("/heartbeat"))
    assert beat["sync"]["offered"] == 3


def test_commands_are_installed_and_kept_in_step(tmp_path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    (src / "check.md").write_text("v1")
    (src / "old.md").write_text("old")
    assert sorted(client.install_commands(src, dst)) == ["check.md", "old.md"]
    assert client.install_commands(src, dst) == []           # nothing changed

    (src / "check.md").write_text("v2")
    (src / "old.md").unlink()
    assert sorted(client.install_commands(src, dst)) == ["-old.md", "check.md"]
    assert (dst / "check.md").read_text() == "v2" and not (dst / "old.md").exists()


def test_a_command_the_user_wrote_is_never_replaced(tmp_path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(); dst.mkdir()
    (src / "check.md").write_text("ours")
    (dst / "check.md").write_text("theirs")
    client.install_commands(src, dst)
    assert (dst / "check.md").read_text() == "theirs"


def _library(tmp_path):
    root = tmp_path / "assets" / "projects"
    for rel in ("pixelcraft/sprites/sheets/vines.png", "pixelcraft/sprites/sheets/vines.json",
                "pixelcraft/references/trees/oak.png", "pixelcraft/palettes/earth.png",
                "pixelcraft/exports/blocks/dirt.png", "pixelcraft/STYLE.md",
                "pixelcraft/sprites/.hidden.png", "Bad Folder/x.png"):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(rel.encode())
    return root


def test_only_generated_images_and_sidecars_are_offered(tmp_path) -> None:
    paths = sorted(f["path"] for f in client.local_images(_library(tmp_path)))
    assert paths == ["sprites/sheets/vines.json", "sprites/sheets/vines.png"]


def test_image_sync_uploads_what_is_wanted_within_budget(tmp_path, monkeypatch) -> None:
    root = _library(tmp_path)
    monkeypatch.setattr(client, "image_root", lambda: root)
    monkeypatch.setattr(client, "IMAGE_BUDGET_FILES", 1)
    calls = []

    def fake(cfg, path, body, **kw):
        calls.append((path, body))
        if path.endswith("/images/check"):
            return {"want": [{"folder": f["folder"], "path": f["path"]} for f in body["files"]]}
        return {}

    monkeypatch.setattr(client, "post", fake)
    result = client.sync_images({})
    assert result == {"offered": 2, "sent": 1, "failed": 0, "pending": 1}
    upload = next(b for p, b in calls if p.endswith("/images/upload"))
    # _library writes each file's own library path as its contents.
    assert base64.b64decode(upload["content_b64"]) == f"pixelcraft/{upload['path']}".encode()


def test_a_failed_image_does_not_stop_the_rest(tmp_path, monkeypatch) -> None:
    root = _library(tmp_path)
    monkeypatch.setattr(client, "image_root", lambda: root)

    def fake(cfg, path, body, **kw):
        if path.endswith("/images/check"):
            return {"want": [{"folder": f["folder"], "path": f["path"]} for f in body["files"]]}
        if body["path"].endswith(".json"):
            raise SystemExit("HTTP 400")
        return {}

    monkeypatch.setattr(client, "post", fake)
    assert client.sync_images({})["sent"] == 1


def test_skills_are_installed_and_kept_in_step(tmp_path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "art").mkdir(parents=True)
    (src / "art" / "SKILL.md").write_text("v1")
    (src / "old").mkdir()
    (src / "old" / "SKILL.md").write_text("old")
    (src / "notaskill").mkdir()                              # no SKILL.md: ignored
    assert sorted(client.install_skills(src, dst)) == ["art", "old"]
    assert client.install_skills(src, dst) == []             # nothing changed

    (src / "art" / "SKILL.md").write_text("v2")
    (src / "old" / "SKILL.md").unlink(); (src / "old").rmdir()
    assert sorted(client.install_skills(src, dst)) == ["-old", "art"]
    assert (dst / "art" / "SKILL.md").read_text() == "v2" and not (dst / "old").exists()
    assert not (dst / "notaskill").exists()


def test_a_skill_the_user_wrote_is_never_replaced_but_an_identical_one_is_adopted(tmp_path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    for name in ("mine", "same"):
        (src / name).mkdir(parents=True)
        (src / name / "SKILL.md").write_text("ours")
    (dst / "mine").mkdir(parents=True)
    (dst / "mine" / "SKILL.md").write_text("theirs")
    (dst / "same").mkdir()
    (dst / "same" / "SKILL.md").write_text("ours")
    assert client.install_skills(src, dst) == []
    assert (dst / "mine" / "SKILL.md").read_text() == "theirs"
    (src / "same" / "SKILL.md").write_text("ours v2")       # adopted, so it now follows
    assert client.install_skills(src, dst) == ["same"]
    assert (dst / "mine" / "SKILL.md").read_text() == "theirs"
