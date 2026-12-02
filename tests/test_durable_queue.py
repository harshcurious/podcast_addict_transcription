import json

import pytest

from durable_queue import DurableQueue


def make(tmp_path, log=None):
    return DurableQueue(tmp_path / "pending", tmp_path / "receipts",
                        (log if log is not None else []).append)


def names(directory):
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


def test_enqueue_persists_the_job_and_leaves_no_temp_file(tmp_path):
    q = make(tmp_path)
    path = q.enqueue("a.json", {"n": 1, "title": "café"})
    assert names(tmp_path / "pending") == ["a.json"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"n": 1, "title": "café"}


def test_enqueue_under_the_same_name_replaces_the_job(tmp_path):
    q = make(tmp_path)
    q.enqueue("a.json", {"n": 1})
    q.enqueue("a.json", {"n": 2})
    seen = []
    assert q.drain(lambda job: seen.append(job) or {"ok": True}) == 0
    assert seen == [{"n": 2}]


def test_handled_job_becomes_a_receipt(tmp_path):
    q = make(tmp_path)
    q.enqueue("a.json", {"n": 1})
    assert q.drain(lambda job: {"done": job["n"]}) == 0
    assert names(tmp_path / "pending") == []
    assert json.loads((tmp_path / "receipts" / "a.json").read_text()) == {"done": 1}


def test_declined_job_stays_pending_and_is_offered_again(tmp_path):
    q = make(tmp_path)
    q.enqueue("a.json", {"n": 1})
    assert q.drain(lambda job: None) == 1
    assert names(tmp_path / "pending") == ["a.json"]
    assert names(tmp_path / "receipts") == []
    assert q.drain(lambda job: {"ok": True}) == 0


def test_a_crashing_handler_keeps_its_job_and_does_not_block_the_rest(tmp_path):
    log = []
    q = make(tmp_path, log)
    q.enqueue("a.json", {"n": 1})
    q.enqueue("b.json", {"n": 2})

    def handler(job):
        if job["n"] == 1:
            raise RuntimeError("boom")
        return {"ok": True}

    assert q.drain(handler) == 1
    assert names(tmp_path / "pending") == ["a.json"]
    assert names(tmp_path / "receipts") == ["b.json"]
    assert "a.json" in log[0] and "boom" in log[0]


def test_unreadable_json_is_quarantined_and_not_retried(tmp_path):
    log = []
    q = make(tmp_path, log)
    (tmp_path / "pending").mkdir()
    (tmp_path / "pending" / "bad.json").write_text("{nope")
    calls = []
    assert q.drain(lambda job: calls.append(job) or {"ok": True}) == 0
    assert calls == []
    assert names(tmp_path / "pending") == ["bad.json.corrupt"]
    assert len(log) == 1 and "moved to bad.json.corrupt" in log[0]
    assert q.drain(lambda job: {"ok": True}) == 0
    assert len(log) == 1


def test_new_work_under_a_name_that_was_accepted_is_handled_again(tmp_path):
    q = make(tmp_path)
    q.enqueue("a.json", {"version": 1})
    assert q.drain(lambda job: {"accepted": job["version"]}) == 0
    q.enqueue("a.json", {"version": 2})  # e.g. a re-cleaned revision of the same Episode
    seen = []
    assert q.drain(lambda job: seen.append(job) or {"accepted": job["version"]}) == 0
    assert seen == [{"version": 2}]
    assert json.loads((tmp_path / "receipts" / "a.json").read_text()) == {"accepted": 2}


def test_a_job_with_a_receipt_is_not_handled_again(tmp_path):
    q = make(tmp_path)
    q.enqueue("a.json", {"n": 1})
    (tmp_path / "receipts").mkdir()
    (tmp_path / "receipts" / "a.json").write_text('{"done": true}')  # crash before unlink
    calls = []
    assert q.drain(lambda job: calls.append(job) or {"ok": True}) == 0
    assert calls == []
    assert names(tmp_path / "pending") == []
    assert json.loads((tmp_path / "receipts" / "a.json").read_text()) == {"done": True}


def test_stale_temp_files_are_removed_and_recent_ones_are_kept(tmp_path, monkeypatch):
    import os
    import time

    q = make(tmp_path)
    q.enqueue("a.json", {"n": 1})
    old = tmp_path / "pending" / ".b.json.abc.tmp"
    recent = tmp_path / "pending" / ".c.json.def.tmp"
    old.write_text("{")
    recent.write_text("{")
    past = time.time() - 7200
    os.utime(old, (past, past))
    assert [p.name for p in q.pending()] == ["a.json"]
    assert not old.exists()
    assert recent.exists()


def test_a_failed_write_leaves_neither_a_job_nor_a_temp_file(tmp_path, monkeypatch):
    q = make(tmp_path)

    class Unserialisable:
        pass

    with pytest.raises(TypeError):
        q.enqueue("a.json", {"bad": Unserialisable()})
    assert names(tmp_path / "pending") == []
