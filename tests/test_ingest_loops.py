import threading

import ingest
from intake import Intake


def wait_for(predicate, timeout=5):
    deadline = threading.Event()
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return True
        deadline.wait(0.01)
    return predicate()


class RacingIntake:
    """Delegates to a real Intake, but runs `hook` once, right after it reports the queue
    empty. That is the window in which an upload used to be stranded."""

    def __init__(self, inner, hook):
        self.inner, self.hook = inner, hook

    def next_job(self):
        job = self.inner.next_job()
        if job is None and self.hook is not None:
            hook, self.hook = self.hook, None
            hook()
        return job

    def finish(self, job, ok):
        return self.inner.finish(job, ok)


def test_an_upload_that_lands_as_the_queue_empties_is_still_transcribed(tmp_path):
    inner = Intake(tmp_path)
    wake, stop, transcribed = threading.Event(), threading.Event(), []
    inner.accept(b"first", raw_name="a.mp3")

    def upload_second():
        inner.accept(b"second", raw_name="b.mp3")
        wake.set()

    intake = RacingIntake(inner, upload_second)

    def transcribe(job):
        transcribed.append(job.name)
        return 0

    thread = threading.Thread(target=ingest.run_forever, args=(
        lambda: ingest.drain_jobs(intake, transcribe=transcribe, notify=lambda *a: None,
                                  postprocess=lambda: None), wake, None, stop))
    wake.set()
    thread.start()
    assert wait_for(lambda: transcribed == ["a.mp3", "b.mp3"])
    stop.set()
    wake.set()
    thread.join(5)
    assert not thread.is_alive()


def test_a_wake_that_arrives_during_a_pass_starts_another_pass():
    wake, stop, calls = threading.Event(), threading.Event(), []

    def step():
        calls.append(1)
        if len(calls) == 1:
            wake.set()  # arrives while the first pass is running
        else:
            stop.set()

    wake.set()
    thread = threading.Thread(target=ingest.run_forever, args=(step, wake, None, stop))
    thread.start()
    thread.join(5)
    assert calls == [1, 1]


def test_postprocess_is_retried_on_its_interval_without_any_upload():
    wake, stop, calls = threading.Event(), threading.Event(), []

    def flush():
        calls.append(1)
        if len(calls) == 3:
            stop.set()
        return 1  # still pending every time

    thread = threading.Thread(target=ingest.run_forever, args=(
        lambda: ingest.postprocess_pass(flush), wake, 0.01, stop))
    thread.start()
    thread.join(5)
    assert len(calls) == 3


def test_a_step_that_raises_does_not_end_the_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "LOGDIR", str(tmp_path))
    monkeypatch.setattr(ingest, "LOG_FILE", str(tmp_path / "ingest.log"))
    wake, stop, calls = threading.Event(), threading.Event(), []

    def step():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        stop.set()

    thread = threading.Thread(target=ingest.run_forever, args=(step, wake, 0.01, stop))
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert len(calls) == 2
    assert "boom" in (tmp_path / "ingest.log").read_text()


class FakeIntake:
    def __init__(self, release):
        self.release = release

    def release_old_failures(self):
        return self.release()


def _run_work_loop(tmp_path, monkeypatch, release):
    monkeypatch.setattr(ingest, "LOGDIR", str(tmp_path))
    monkeypatch.setattr(ingest, "LOG_FILE", str(tmp_path / "ingest.log"))
    wake, stop, passes = threading.Event(), threading.Event(), []

    def drain():
        passes.append(1)
        stop.set()

    thread = threading.Thread(target=ingest.work_loop,
                              args=(FakeIntake(release), wake, stop, drain))
    thread.start()
    wake.set()
    thread.join(5)
    assert not thread.is_alive()
    return passes, (tmp_path / "ingest.log").read_text()


def test_work_loop_releases_old_failures_then_drains(tmp_path, monkeypatch):
    passes, text = _run_work_loop(tmp_path, monkeypatch, lambda: ["ep.mp3"])
    assert passes == [1]
    assert "released 1 failed Episode(s)" in text and "ep.mp3" in text


def test_work_loop_keeps_going_when_releasing_fails(tmp_path, monkeypatch):
    def broken():
        raise OSError("unreadable")

    passes, text = _run_work_loop(tmp_path, monkeypatch, broken)
    assert passes == [1]
    assert "could not release old failures" in text
