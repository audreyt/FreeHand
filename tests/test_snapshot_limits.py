"""The store is a bounded undo history, not a second working copy of downloads."""
from __future__ import annotations

import os
import shutil
import time

import pytest

from freehand import cli, session, snapshots
from freehand.snapshots import Snapshots


@pytest.fixture
def store(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return Snapshots(session.create(work, interactive=True), work)


def finish(store, start):
    diff = store.diff(start)
    store.finish(start, diff["to"])
    return diff


def test_growing_file_is_not_a_deletion_even_when_forced(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 10)
    movie, note = store.workdir / "video.bin", store.workdir / "note"
    movie.touch()
    note.write_text("before")
    start = store.checkpoint("download")
    movie.write_bytes(b"x" * 11)
    note.write_text("after")
    diff = finish(store, start)
    assert [f["path"] for f in diff["files"]] == ["note"] and "video.bin" not in diff["patch"]
    assert not store._git("ls-tree", diff["to"], "--", "video.bin")
    movie.write_bytes(b"y" * 20)
    assert store.restore_paths(start, ["video.bin"]) == []
    assert store.undo(require_end=True, force=True)[1] == [("M", "note")]
    assert movie.read_bytes() == b"y" * 20 and note.read_text() == "before"


def test_downloads_are_excluded_but_an_ordinary_document_is_saved(store):
    for name in ["video.part", "file.crdownload", "file.download"]:
        (store.workdir / name).touch()
    (store.workdir / "data.csv").write_bytes(b"a" * 1_500_000)
    start = store.checkpoint("initial")
    assert store._git("ls-tree", "--name-only", start).splitlines() == ["data.csv"]
    assert snapshots.MAX_FILE_BYTES == 10 * 1024**2 and snapshots.MAX_TURN_BYTES == 100 * 1024**2


def test_growth_during_add_cannot_write_a_large_blob(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 10)
    path = store.workdir / "new"
    path.touch()
    run = store._git

    def race(*args, **kwargs):
        if args[0] == "add":
            path.write_bytes(b"x" * 500)
        return run(*args, **kwargs)

    monkeypatch.setattr(store, "_git", race)
    assert store.checkpoint("growing") and path.stat().st_size == 500
    objects = run("cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectsize)")
    assert all(int(size) <= 10 for kind, size in map(str.split, objects.splitlines()) if kind == "blob")
    store.undo()
    assert path.stat().st_size == 500


def test_budget_failure_does_not_publish_a_partial_checkpoint(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    (store.workdir / "seed").write_text("ok")
    start = store.checkpoint("small start")
    assert start and store.disabled is None
    for name in ["a", "b"]:
        (store.workdir / name).write_text("123456")
    with pytest.raises(snapshots.SnapshotLimit, match="budget"):
        finish(store, start)
    assert not store.has_checkpoint(start) and not store.entries()
    assert "budget" in store.disabled
    # Next turn recovers by omitting pre-existing over-budget files instead of disabling undo forever.
    recovered = store.checkpoint("recover")
    assert recovered and store.disabled is None
    assert store._git("ls-tree", "--name-only", recovered).splitlines() == ["seed"]
    assert (store.workdir / "a").read_text() == "123456" and (store.workdir / "b").read_text() == "123456"


def test_turn_start_overflow_omits_largest_files_safely_and_keeps_undo_on(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    small = store.workdir / "small.txt"
    big1 = store.workdir / "big1.bin"
    big2 = store.workdir / "big2.bin"
    small.write_text("abcd")
    big1.write_bytes(b"1" * 8)
    big2.write_bytes(b"2" * 9)

    start = store.checkpoint("initial overflow")
    assert start and store.disabled is None
    assert store._git("ls-tree", "--name-only", start).splitlines() == ["small.txt"]

    small.write_text("wxyz")
    diff = finish(store, start)
    assert [f["path"] for f in diff["files"]] == ["small.txt"]
    assert store.undo(require_end=True, force=True)[1] == [("M", "small.txt")]
    assert small.read_text() == "abcd"
    assert big1.read_bytes() == b"1" * 8 and big2.read_bytes() == b"2" * 9

    second = store.checkpoint("unchanged skipped files cost zero")
    assert second and store.entries()[-1]["bytes"] == 0

    # Shrinking a previously budget-skipped file brings it back into undo coverage on the next checkpoint.
    big1.write_bytes(b"123")
    third = store.checkpoint("shrunk big1")
    assert third and sorted(store._git("ls-tree", "--name-only", third).splitlines()) == ["big1.bin", "small.txt"]
    assert big2.read_bytes() == b"2" * 9


def test_legacy_restore_blocks_on_budget_skipped_file_in_directory(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    note = store.workdir / "note"
    note.write_text("old")
    start = store.checkpoint("before dir")
    note.unlink()
    note.mkdir()
    (note / "big1.bin").write_bytes(b"1" * 8)
    (note / "big2.bin").write_bytes(b"2" * 9)
    assert store.checkpoint("record budget skip")
    with pytest.raises(snapshots.SnapshotBlocked):
        store.restore(start)
    assert (note / "big1.bin").read_bytes() == b"1" * 8


def test_upgrade_and_project_commits_borrow_clean_head_without_spending_budget(store, monkeypatch):
    import subprocess

    def git(*args):
        subprocess.run([*snapshots.GIT, *snapshots.IDENTITY, *args], cwd=store.workdir, check=True)

    git("init", "-q")
    committed = store.workdir / "committed.bin"
    same_size_dirty = store.workdir / "same.txt"
    committed.write_bytes(b"c" * 40)
    same_size_dirty.write_bytes(b"aaaa")
    git("add", ".")
    git("commit", "-qm", "base")

    # Simulate a pre-#1200 store that excluded committed.bin (>1 MiB) and has no bounded-index yet.
    assert store.checkpoint("initial")
    exclude = store.git_dir / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as fp:
        fp.write("/committed.bin\n")
    store._git("update-index", "--force-remove", "committed.bin")
    (store.git_dir / "bounded-index").unlink()

    same_size_dirty.write_bytes(b"bbbb")
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    project_index = store.workdir / ".git" / "index"
    before = project_index.read_bytes()

    upgraded = store.checkpoint("upgrade")
    assert upgraded and store.disabled is None
    assert sorted(store._git("ls-tree", "--name-only", upgraded).splitlines()) == ["committed.bin", "same.txt"]
    assert store._git("show", upgraded + ":same.txt") == "bbbb"
    assert store.entries()[-1]["bytes"] == 4
    assert project_index.read_bytes() == before

    # A later project commit (e.g. git pull) larger than MAX_TURN_BYTES is also borrowed at zero budget.
    pulled = store.workdir / "pulled.bin"
    pulled.write_bytes(b"p" * 50)
    git("add", "pulled.bin")
    git("commit", "-qm", "pull")
    before = project_index.read_bytes()

    after_pull = store.checkpoint("after pull")
    assert after_pull and store.disabled is None
    assert "pulled.bin" in store._git("ls-tree", "--name-only", after_pull).splitlines()
    assert store.entries()[-1]["bytes"] == 0
    assert project_index.read_bytes() == before


def test_borrow_head_in_subdirectory_and_autocrlf_fallback(tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "repo"
    sub = repo / "sub"
    sub.mkdir(parents=True)

    def git(*args):
        subprocess.run([*snapshots.GIT, *snapshots.IDENTITY, *args], cwd=repo, check=True)

    git("init", "-q")
    git("config", "core.autocrlf", "true")
    (sub / "asset.bin").write_bytes(b"x" * 40)
    git("add", ".")
    git("commit", "-qm", "sub base")

    store = Snapshots(session.create(sub, interactive=True), sub)
    assert store.checkpoint("initial")
    (sub / "added.bin").write_bytes(b"y" * 45)
    git("add", "sub/added.bin")
    git("commit", "-qm", "add in sub")

    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    project_index = repo / ".git" / "index"
    before = project_index.read_bytes()

    ckpt = store.checkpoint("sub borrow")
    assert ckpt and store.disabled is None
    assert sorted(store._git("ls-tree", "--name-only", ckpt).splitlines()) == ["added.bin", "asset.bin"]
    assert store.entries()[-1]["bytes"] == 0
    assert project_index.read_bytes() == before


def test_no_new_snapshot_when_disk_space_is_low(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MIN_FREE_BYTES", 10**18)
    assert store.checkpoint("low space") is None and "disk" in store.disabled
    monkeypatch.setattr(snapshots, "MIN_FREE_BYTES", 0)
    assert store.checkpoint("ok")


def test_history_bound_idle_expiry_and_live_branch(store, monkeypatch):
    assert snapshots.MAX_CHECKPOINTS == 100 and snapshots.RETENTION_DAYS == 30
    monkeypatch.setattr(snapshots, "MAX_CHECKPOINTS", 2)
    path = store.workdir / "file"
    for value in ["a", "b", "c"]:
        start = store.checkpoint(value)
        path.write_text(value)
        finish(store, start)
    assert [e["label"] for e in store.entries()] == ["b", "c"]
    branch = Snapshots(session.create(store.workdir, interactive=True), store.workdir)
    shutil.copy2(store.index, branch.index)
    old = time.time() - 31 * 86400
    entries = store.entries()
    for entry in entries:
        entry.update(time=old, end_time=old)
    store._save(entries)
    assert not store.entries() and len(branch.entries()) == 2
    assert cli.main(["gc"]) == 0
    assert not store.entries() and path.read_text() == "c"
    assert branch.undo(require_end=True)[1] == [("M", "file")]
    assert path.read_text() == "b"


def test_gc_only_removes_stale_temporary_objects(store):
    assert store.checkpoint("first")
    directory = store.git_dir / "objects" / "ff"
    directory.mkdir(exist_ok=True)
    stale = directory / "tmp_obj_abcd12"
    recent = directory / "tmp_obj_new123"
    other = directory / "not_a_git_temp"
    for path in [stale, recent, other]:
        path.write_bytes(b"data")
    os.utime(stale, (1, 1))
    assert cli.main(["gc", "--dry-run"]) == 0 and stale.exists()
    assert cli.main(["gc"]) == 0 and not stale.exists()
    assert recent.exists() and other.exists()


def test_dry_run_does_not_clear_an_index_lock(store):
    assert store.checkpoint("first")
    lock = store.git_dir / "index.lock"
    lock.touch()
    assert cli.main(["gc", "--dry-run"]) == 0 and lock.exists()


def test_gc_reclaims_old_blobs_without_touching_another_session(store, monkeypatch):
    from freehand import snapshot_gc

    old = int(time.time() - 32 * 86400)
    path = store.workdir / "one"
    path.write_bytes(os.urandom(2048))
    first = store.checkpoint("gone")
    oid = store._git("rev-parse", first + ":one").strip()
    # Git keeps even old blobs reachable from a recent unreferenced tree. Age the whole first snapshot.
    for item in (store.git_dir / "objects").glob("??/*"):
        os.utime(item, (old, old))
    path.write_text("keep this")
    other = Snapshots(session.create(store.workdir, interactive=True), store.workdir)
    live = other.checkpoint("keep")
    assert store.drop(first)
    # Advance the pin grace period independently of Git's own on-disk prune cutoff.
    with monkeypatch.context() as age:
        future = time.time() + 2 * 86400
        age.setattr(time, "time", lambda: future)
        report = snapshot_gc.maintain(store.git_dir)
    assert not any("skipped" in action for action in report), report
    assert not store._git("cat-file", "-t", oid, check=False).strip()
    assert store._git("show", live + ":one") == "keep this" and path.read_text() == "keep this"


def test_turn_shares_one_budget_and_never_falls_back_to_unsafe_undo(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    path = store.workdir / "note"
    path.write_bytes(b"before")
    start = store.checkpoint("before and after")
    path.write_bytes(b"after")
    with pytest.raises(snapshots.SnapshotLimit, match="budget"):
        finish(store, start)
    assert not store.has_checkpoint(start) and store.undo(force=True) is None
    assert path.read_bytes() == b"after" and store.checkpoint("recovered")


def test_grown_after_turn_is_safe_even_in_force_and_single_file_restore(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 12)
    path = store.workdir / "notes.txt"
    path.write_bytes(b"original")
    start = store.checkpoint("edit")
    path.write_bytes(b"new")
    finish(store, start)
    path.write_bytes(b"later changes" * 10)
    assert store.restore_paths(start, [path.name]) == []
    assert store.undo(require_end=True, force=True)[1] == []
    assert path.read_bytes() == b"later changes" * 10


def test_legacy_restore_will_not_remove_a_directory_holding_an_omitted_file(store):
    path = store.workdir / "note"
    path.write_text("old")
    start = store.checkpoint("folder replacement")
    path.unlink()
    path.mkdir()
    (path / "video.part").write_bytes(b"not in snapshots")
    with pytest.raises(snapshots.SnapshotBlocked):
        store.restore(start)
    assert (path / "video.part").read_bytes() == b"not in snapshots"


def test_gc_respects_in_use_store_and_trash_pins(store, monkeypatch):
    from freehand import snapshot_gc

    (store.workdir / "note").write_text("recoverable")
    commit = store.checkpoint("session")
    ref = snapshot_gc.PIN + commit
    session.trash(store.index.parent)
    future = time.time() + 32 * 86400
    monkeypatch.setattr(time, "time", lambda: future)
    with store._locked():
        assert any("skipped" in item for item in snapshot_gc.maintain(store.git_dir))
    assert snapshot_gc.maintain(store.git_dir) == []
    assert store._git("rev-parse", ref).strip() == commit
    assert store._git("show", commit + ":note") == "recoverable"


def test_gc_skips_unknown_history_instead_of_guessing(store):
    from freehand import snapshot_gc

    start = store.checkpoint("first")
    store.index.write_text("truncated")
    assert any("skipped" in action for action in snapshot_gc.maintain(store.git_dir))
    assert store._git("rev-parse", snapshot_gc.PIN + start).strip() == start


def test_legacy_chain_migrates_only_after_live_anchors_are_pinned(store, monkeypatch):
    from freehand import snapshot_gc

    (store.workdir / "file").write_text("old contents")
    initial = store.checkpoint("live")
    # Simulate a pre-upgrade store where the default branch is the only reference to the ancestry.
    store._git("update-ref", "HEAD", initial)
    store._git("update-ref", "-d", snapshot_gc.PIN + initial)
    store._git("commit", "--allow-empty", "-qm", "legacy tip")
    # Reproduce subprocess text-mode newline translation on Windows, also on POSIX runners.
    run = snapshots._Store._git

    def windows_input(*args, **kwargs):
        if "--stdin" in args:
            kwargs["stdin"] = kwargs["stdin"].replace("\n", "\r\n")
        return run(*args, **kwargs)

    monkeypatch.setattr(snapshots._Store, "_git", windows_input)
    advance = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: advance)
    assert not any("skipped" in s for s in snapshot_gc.maintain(store.git_dir))
    assert not store._git("rev-parse", "-q", "--verify", "HEAD", check=False)
    assert store._git("rev-parse", snapshot_gc.PIN + initial).strip() == initial
    assert store._git("show", initial + ":file") == "old contents"


def test_git_baseline_is_borrowed_without_spending_the_turn_budget(store, monkeypatch):
    import subprocess

    def git(*args):
        subprocess.run([*snapshots.GIT, *snapshots.IDENTITY, *args], cwd=store.workdir, check=True)

    git("init", "-q")
    (store.workdir / "project").write_bytes(b"committed" * 10)
    (store.workdir / "video.part").write_bytes(b"partial")
    (store.workdir / "big").write_bytes(b"big" * 100)
    (store.workdir / "dirty").write_text("before")
    (store.workdir / "local").write_text("not tracked here")
    git("add", ".")
    git("commit", "-qm", "base")
    (store.workdir / "dirty").write_text("a")
    (store.workdir / ".gitignore").write_text("local\n")
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 12)
    project_index = store.workdir / ".git" / "index"
    before = project_index.read_bytes()
    start = store.checkpoint("baseline")
    assert start, store.disabled
    assert store._git("ls-tree", "--name-only", start).splitlines() == [".gitignore", "dirty", "project"]
    assert store._git("show", start + ":dirty") == "a"
    assert project_index.read_bytes() == before


def test_upgrade_reconsiders_old_one_mib_exclusions_but_respects_gitignore(store):
    path = store.workdir / "data.csv"
    path.write_bytes(b"v" * 1_500_000)
    (store.workdir / "secret.csv").write_bytes(b"ignored")
    (store.workdir / ".gitignore").write_text("secret.csv\n")
    assert store.checkpoint("initial")
    exclude = store.git_dir / "info" / "exclude"
    exclude.write_text("# git template\n" + exclude.read_text())
    with exclude.open("a") as fp:
        fp.write("/data.csv\n/secret.csv\n")
    store._git("update-index", "--force-remove", "data.csv")
    (store.git_dir / "bounded-index").unlink()
    current = store.checkpoint("upgraded")
    assert exclude.read_text().startswith("# git template\n")
    assert store._git("ls-tree", "--name-only", current).splitlines() == [".gitignore", "data.csv"]


def test_nested_private_state_is_not_part_of_the_turn(tmp_path, isolated_home):
    store = Snapshots(session.create(tmp_path, interactive=True), tmp_path)
    private = isolated_home / "internal.txt"
    private.write_text("before")
    # An old index may already track Freehand's files, even its own changing object store.
    store._git("init", "-q")
    store._git("add", "--", private.relative_to(tmp_path).as_posix())
    start = store.checkpoint("make a file")
    assert start, store.disabled
    assert not store._git("ls-tree", "-r", "--name-only", start)
    private.write_text("after")
    (tmp_path / "made.txt").write_text("hi")
    assert [f["path"] for f in finish(store, start)["files"]] == ["made.txt"]
    assert store.undo(require_end=True)[1] == [("A", "made.txt")]
    assert private.read_text() == "after"



def test_snapshot_policy_matches_verified_cases():
    import json
    from pathlib import Path
    from freehand import snapshot_policy

    cases = json.loads((Path(__file__).resolve().parents[1] / "policy" / "snapshots" / "cases.json").read_text())
    assert len(cases) == 39
    for row in cases:
        got = snapshot_policy.FUNCTIONS[row["fn"]](*row["args"])
        assert got == row["expected"] and type(got) is type(row["expected"]), row


def test_snapshots_caller_delegates_to_generated_policy(store, monkeypatch):
    from freehand import snapshot_policy

    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    (store.workdir / "a").write_text("123456")
    (store.workdir / "b").write_text("123456")
    # Breaking stage_mode to force rejection (2) proves the caller obeys snapshot_policy, not a Python copy.
    monkeypatch.setattr(snapshot_policy, "stage_mode", lambda *_args: 2)
    assert store.checkpoint("forced reject") is None and "budget" in store.disabled


def test_deferred_refresh_allows_tools_but_keeps_checkpoint_busy(store, monkeypatch):
    # not Bend: synchronize the snapshot thread with a simulated slow Git index refresh.
    import threading

    refreshing, release = threading.Event(), threading.Event()

    def checkpoint(label):
        store._worker.needs_refresh = True
        return "recorded"

    def refresh():
        refreshing.set()
        release.wait(5)

    monkeypatch.setattr(store, "checkpoint", checkpoint)
    monkeypatch.setattr(store, "_refresh_index", refresh)
    replies = []
    gate = store.checkpoint_async("snapshot", replies.append)
    try:
        assert refreshing.wait(5)
        assert gate.wait(0) and replies == ["recorded"]
        assert not gate.done.is_set()
    finally:
        release.set()
    assert gate.done.wait(5)
