import json
import os
import threading

import pytest

from intake import Intake, UnsupportedAudio, safe_name, show_from_name, show_from_path

PHONE = "/storage/emulated/0/Android/media/com.bambuna.podcastaddict/podcast/Demo Show/ep.mp3"


def ledger(root):
    path = root / "seen.json"
    return json.loads(path.read_text()) if path.exists() else {}


def test_name_and_show_helpers():
    assert safe_name("../Morning Brew - Episode?.mp3") == "Morning Brew - Episode_.mp3"
    assert safe_name("") == "episode.mp3"
    assert safe_name("no-extension") == "no-extension.mp3"
    assert show_from_path(PHONE) == "Demo Show"
    assert show_from_path("/x/podcast/ep.mp3") == ""
    assert show_from_name("Some Show - Episode 1.mp3") == "Some Show"
    assert show_from_name("abc123.mp3") == ""


def test_accept_queues_audio_with_sidecar(tmp_path):
    intake = Intake(tmp_path, now=lambda: "2026-01-01T00:00:00")
    got = intake.accept(b"audio", raw_name="ep.mp3", phone_path=PHONE,
                        fields={"source_device": "Pixel"})
    assert (got.status, got.name, got.show) == ("queued", "ep.mp3", "Demo Show")
    assert (tmp_path / "inbox" / "ep.mp3").read_bytes() == b"audio"
    meta = json.loads((tmp_path / "inbox" / "ep.mp3.json").read_text())
    assert meta["sha256"] == got.sha256
    assert meta["bytes"] == 5
    assert meta["source_path"] == PHONE
    assert meta["source_device"] == "Pixel"
    assert meta["received_at"] == "2026-01-01T00:00:00"
    assert ledger(tmp_path) == {got.sha256: {"name": "ep.mp3", "at": "2026-01-01T00:00:00"}}
    assert intake.status() == {"queue": ["ep.mp3"], "staged": [], "failed": []}


def test_same_bytes_are_a_duplicate_even_under_another_name(tmp_path):
    intake = Intake(tmp_path)
    first = intake.accept(b"audio", raw_name="a.mp3")
    again = intake.accept(b"audio", raw_name="b.mp3")
    assert again.status == "duplicate"
    assert again.existing["name"] == "a.mp3"
    assert again.sha256 == first.sha256
    assert intake.status()["queue"] == ["a.mp3"]


def test_non_audio_name_is_rejected_and_leaves_nothing(tmp_path):
    intake = Intake(tmp_path)
    with pytest.raises(UnsupportedAudio):
        intake.accept(b"x", raw_name="notes.txt")
    assert os.listdir(tmp_path / "inbox") == []
    assert ledger(tmp_path) == {}


def test_show_falls_back_from_hint_to_path_to_name(tmp_path):
    intake = Intake(tmp_path)
    assert intake.accept(b"1", raw_name="a.mp3", show_hint=" Hinted ",
                         phone_path=PHONE).show == "Hinted"
    assert intake.accept(b"2", raw_name="b.mp3", phone_path=PHONE).show == "Demo Show"
    assert intake.accept(b"3", raw_name="My Show - Ep.mp3").show == "My Show"


def test_staged_episode_waits_for_completion(tmp_path):
    intake = Intake(tmp_path, require_completed=True, now=lambda: "T")
    got = intake.accept(b"audio", raw_name="ep.mp3", show_hint="S")
    assert got.status == "staged_until_completion"
    assert intake.next_job() is None
    assert intake.status()["staged"] == ["ep.mp3"]

    done = intake.complete("ep.mp3", completed_at="2026-02-02", source="")
    assert done.status == "queued_after_completion"
    assert done.meta["completed_at"] == "2026-02-02"
    assert done.meta["completion_source"] == "Tasker"
    assert done.meta["sha256"] == got.sha256
    assert intake.next_job().name == "ep.mp3"
    assert os.listdir(tmp_path / "staged") == []

    assert intake.complete("ep.mp3").status == "already_queued"
    assert intake.complete("never-seen.mp3").status == "not_found"


def test_complete_after_processing_reports_already_processed(tmp_path):
    intake = Intake(tmp_path)
    intake.accept(b"audio", raw_name="ep.mp3")
    intake.finish(intake.next_job(), ok=True)
    assert intake.complete("ep.mp3").status == "already_processed"


def test_jobs_come_in_name_order_with_their_sidecar(tmp_path):
    intake = Intake(tmp_path)
    intake.accept(b"2", raw_name="b.mp3", show_hint="B")
    intake.accept(b"1", raw_name="a.mp3", show_hint="A")
    job = intake.next_job()
    assert (job.name, job.meta["show"]) == ("a.mp3", "A")
    assert job.audio_path == str(tmp_path / "inbox" / "a.mp3")
    assert job.meta_path == job.audio_path + ".json"


@pytest.mark.parametrize("keep", [True, False])
def test_successful_job_is_archived_or_deleted(tmp_path, keep):
    intake = Intake(tmp_path, keep_audio=keep)
    got = intake.accept(b"audio", raw_name="ep.mp3")
    intake.finish(intake.next_job(), ok=True)
    assert os.listdir(tmp_path / "inbox") == []
    assert (tmp_path / "archive" / "ep.mp3").exists() is keep
    assert intake.next_job() is None
    # A transcribed Episode stays deduplicated.
    assert got.sha256 in ledger(tmp_path)
    assert intake.accept(b"audio", raw_name="ep.mp3").status == "duplicate"


def test_failed_episode_can_be_uploaded_again(tmp_path):
    intake = Intake(tmp_path)
    intake.accept(b"audio", raw_name="ep.mp3")
    intake.accept(b"other", raw_name="other.mp3")
    intake.finish(intake.next_job(), ok=False)

    assert (tmp_path / "inbox" / "ep.mp3.failed").read_bytes() == b"audio"
    assert not (tmp_path / "inbox" / "ep.mp3.json").exists()
    assert intake.status() == {"queue": ["other.mp3"], "staged": [], "failed": ["ep.mp3"]}
    assert [e["name"] for e in ledger(tmp_path).values()] == ["other.mp3"]

    retry = intake.accept(b"audio", raw_name="ep.mp3")
    assert retry.status == "queued"
    assert intake.next_job().name == "ep.mp3"


def test_failure_with_unreadable_sidecar_releases_only_that_episode(tmp_path):
    intake = Intake(tmp_path)
    earlier = intake.accept(b"earlier", raw_name="episode.mp3")
    intake.finish(intake.next_job(), ok=True)
    intake.accept(b"later", raw_name="episode.mp3")
    (tmp_path / "inbox" / "episode.mp3.json").write_text("{not json")
    intake.finish(intake.next_job(), ok=False)
    assert list(ledger(tmp_path)) == [earlier.sha256]


def test_concurrent_uploads_all_reach_the_ledger(tmp_path):
    intake = Intake(tmp_path)
    threads = [threading.Thread(target=intake.accept, args=(str(i).encode(),),
                                kwargs={"raw_name": f"ep{i}.mp3"}) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ledger(tmp_path)) == 20
    assert len(intake.status()["queue"]) == 20


def test_existing_ledger_and_queue_survive_a_restart(tmp_path):
    first = Intake(tmp_path)
    first.accept(b"audio", raw_name="ep.mp3")
    second = Intake(tmp_path)
    assert second.accept(b"audio", raw_name="ep.mp3").status == "duplicate"
    assert second.next_job().name == "ep.mp3"


def test_same_name_same_bytes_is_a_duplicate_and_the_queued_file_is_untouched(tmp_path):
    intake = Intake(tmp_path)
    intake.accept(b"one", raw_name="ep.mp3")
    (tmp_path / "seen.json").unlink()  # ledger lost: the file on disk still decides
    again = intake.accept(b"one", raw_name="ep.mp3")
    assert again.status == "duplicate"
    assert (tmp_path / "inbox" / "ep.mp3").read_bytes() == b"one"
    assert sorted(os.listdir(tmp_path / "inbox")) == ["ep.mp3", "ep.mp3.json"]
    assert list(ledger(tmp_path)) == [again.sha256]


def test_same_name_different_bytes_replaces_the_waiting_copy(tmp_path):
    intake = Intake(tmp_path)
    old = intake.accept(b"old", raw_name="ep.mp3", fields={"source_app": "old"})
    new = intake.accept(b"new!", raw_name="ep.mp3", fields={"source_app": "new"})
    assert new.status == "queued"
    assert (tmp_path / "inbox" / "ep.mp3").read_bytes() == b"new!"
    assert json.loads((tmp_path / "inbox" / "ep.mp3.json").read_text())["source_app"] == "new"
    assert list(ledger(tmp_path)) == [new.sha256]
    assert old.sha256 not in ledger(tmp_path)


def test_same_name_while_transcribing_is_kept_under_a_new_name(tmp_path):
    intake = Intake(tmp_path)
    intake.accept(b"old", raw_name="ep.mp3")
    job = intake.next_job()
    again = intake.accept(b"new!", raw_name="ep.mp3")
    assert again.name.startswith("ep [") and again.name.endswith("].mp3")
    assert (tmp_path / "inbox" / "ep.mp3").read_bytes() == b"old"
    intake.finish(job, ok=True)
    assert (tmp_path / "archive" / "ep.mp3").read_bytes() == b"old"
    assert intake.next_job().name == again.name


def test_completing_a_staged_episode_replaces_a_different_queued_copy(tmp_path):
    intake = Intake(tmp_path)
    intake.accept(b"old", raw_name="ep.mp3")
    intake.require_completed = True
    intake.accept(b"new!", raw_name="ep.mp3")
    done = intake.complete("ep.mp3", completed_at="2026-01-01T10:00:00")
    assert done.status == "queued_after_completion"
    assert (tmp_path / "inbox" / "ep.mp3").read_bytes() == b"new!"
    assert not (tmp_path / "staged" / "ep.mp3").exists()
    assert list(ledger(tmp_path)) == [done.meta["sha256"]]


def test_completing_a_staged_copy_identical_to_the_queued_one_drops_it(tmp_path):
    import hashlib

    intake = Intake(tmp_path)
    intake.accept(b"same", raw_name="ep.mp3")
    (tmp_path / "staged" / "ep.mp3").write_bytes(b"same")
    (tmp_path / "staged" / "ep.mp3.json").write_text(
        json.dumps({"sha256": hashlib.sha256(b"same").hexdigest()}))
    assert intake.complete("ep.mp3").status == "already_queued"
    assert not (tmp_path / "staged" / "ep.mp3").exists()
    assert (tmp_path / "inbox" / "ep.mp3").read_bytes() == b"same"


def test_archiving_waits_for_the_cleanup_lock_but_uploads_do_not(tmp_path):
    import fcntl
    import threading

    intake = Intake(tmp_path)
    intake.accept(b"new audio", raw_name="ep.mp3")
    job = intake.next_job()
    (tmp_path / "logs").mkdir()
    with open(tmp_path / "logs" / "audio-cleanup.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # the cleanup is running
        worker = threading.Thread(target=intake.finish, args=(job, True))
        worker.start()
        worker.join(0.3)
        assert worker.is_alive()
        assert not (tmp_path / "archive" / "ep.mp3").exists()
        assert intake.accept(b"other", raw_name="other.mp3").status == "queued"
        fcntl.flock(lock, fcntl.LOCK_UN)
        worker.join(5)
    assert not worker.is_alive()
    assert (tmp_path / "archive" / "ep.mp3").read_bytes() == b"new audio"


def test_a_failure_does_not_wait_for_the_cleanup_lock(tmp_path):
    import fcntl

    intake = Intake(tmp_path)
    intake.accept(b"audio", raw_name="ep.mp3")
    (tmp_path / "logs").mkdir()
    with open(tmp_path / "logs" / "audio-cleanup.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        intake.finish(intake.next_job(), ok=False)  # returns without the lock
    assert (tmp_path / "inbox" / "ep.mp3.failed").exists()


def _fail_the_old_way(intake, payload, name):
    """What the old code left behind: the audio as .failed, its digest still in the Ledger."""
    intake.accept(payload, raw_name=name)
    job = intake.next_job()
    os.replace(job.audio_path, job.audio_path + ".failed")
    os.unlink(job.meta_path)
    intake._running.discard(job.name)


def test_old_failures_are_released_so_they_can_be_uploaded_again(tmp_path):
    intake = Intake(tmp_path)
    _fail_the_old_way(intake, b"long episode", "ep.mp3")
    kept = intake.accept(b"other", raw_name="other.mp3")
    assert intake.accept(b"long episode", raw_name="ep.mp3").status == "duplicate"

    assert intake.release_old_failures() == ["ep.mp3"]
    assert list(ledger(tmp_path)) == [kept.sha256]
    assert intake.accept(b"long episode", raw_name="ep.mp3").status == "queued"
    assert intake.release_old_failures() == []  # nothing left to do on the next start


def test_an_old_failure_keeps_its_entry_when_a_good_copy_exists(tmp_path):
    intake = Intake(tmp_path)
    _fail_the_old_way(intake, b"episode", "ep.mp3")
    (tmp_path / "archive" / "ep.mp3").write_bytes(b"episode")  # later re-uploaded and done
    assert intake.release_old_failures() == []
    assert intake.accept(b"episode", raw_name="ep.mp3").status == "duplicate"


def test_releasing_ignores_failures_the_ledger_no_longer_holds(tmp_path):
    intake = Intake(tmp_path)
    intake.accept(b"bad", raw_name="ep.mp3")
    intake.finish(intake.next_job(), ok=False)  # the new code releases at once
    before = (tmp_path / "seen.json").read_text()
    assert intake.release_old_failures() == []
    assert (tmp_path / "seen.json").read_text() == before
