import datetime as dt
import json

import pytest

import hindsight_save
from durable_queue import DurableQueue

T0 = dt.datetime(2026, 12, 5, 12, 0, tzinfo=dt.timezone.utc)


class Hindsight:
    """Answers operation status requests from a script of states; records retry requests."""

    def __init__(self, *states, retry_status=200, child_retry_at=None):
        self.states, self.retries, self.retry_status = list(states), [], retry_status
        self.child_retry_at = child_retry_at

    def get(self, url, timeout):
        if url.endswith("/op-child"):
            return 200, json.dumps({"status": "pending", "next_retry_at": self.child_retry_at})
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if state == 404:
            return 404, '{"detail": "not found"}'
        if isinstance(state, Exception):
            raise state
        return 200, json.dumps({"status": state, "error_message":
                                "Fact extraction failed" if state == "failed" else None,
                                "child_operations": [{"operation_id": "op-child",
                                                      "status": "pending"}]})

    def post(self, url, body, timeout):
        self.retries.append(url)
        return self.retry_status, json.dumps({"success": self.retry_status == 200})


@pytest.fixture
def receipts(tmp_path, monkeypatch):
    logs, sent = [], []
    monkeypatch.setattr(hindsight_save, "log", logs.append)
    queue = DurableQueue(tmp_path / "pending", tmp_path / "receipts", logs.append)
    monkeypatch.setattr(hindsight_save, "QUEUE", queue)
    queue.write_receipt("a.json", {
        "accepted_at": T0.isoformat(), "title": "Ep", "document_id": "podcast:aa",
        "content_sha256": "c", "request_operation_id": "op-a", "response": {}})

    def check(hindsight, at=T0):
        return hindsight_save.check_operations(
            get=hindsight.get, post=hindsight.post,
            send=lambda message, log: sent.append(message), now=at)

    def receipt():
        return json.loads((tmp_path / "receipts" / "a.json").read_text())

    return check, receipt, sent, logs


def test_a_completed_operation_is_recorded_and_not_asked_again(receipts):
    check, receipt, sent, _ = receipts
    hindsight = Hindsight("completed")
    assert check(hindsight) == 0
    assert receipt()["operation_status"] == "completed"
    hindsight.get = lambda url, timeout: pytest.fail("asked again")
    assert check(hindsight) == 0
    assert sent == [] and hindsight.retries == []


def test_a_failed_operation_is_retried_with_growing_gaps(receipts):
    check, receipt, sent, _ = receipts
    hindsight = Hindsight("failed")
    assert check(hindsight) == 1
    assert hindsight.retries == [hindsight_save.API_URL +
                                 "/v1/default/banks/podcast-addict/operations/op-a/retry"]
    assert receipt()["operation_retries"] == 1
    assert "Fact extraction failed" in receipt()["operation_error"]

    check(hindsight, T0 + dt.timedelta(minutes=5))      # too soon
    assert len(hindsight.retries) == 1
    check(hindsight, T0 + dt.timedelta(minutes=11))     # first gap is 10 minutes
    assert len(hindsight.retries) == 2
    check(hindsight, T0 + dt.timedelta(minutes=40))     # second gap is an hour
    assert len(hindsight.retries) == 2
    check(hindsight, T0 + dt.timedelta(minutes=72))
    assert len(hindsight.retries) == 3
    assert sent == []


def test_the_owner_is_told_once_after_three_failed_retries_and_retries_go_on(receipts):
    check, receipt, sent, _ = receipts
    hindsight = Hindsight("failed")
    at = T0
    for _ in range(3):
        check(hindsight, at)
        at += dt.timedelta(days=1)
    assert sent == []
    check(hindsight, at)
    check(hindsight, at + dt.timedelta(days=1))
    assert len(sent) == 1 and "'Ep'" in sent[0] and "Fact extraction failed" in sent[0]
    assert len(hindsight.retries) == 5
    assert receipt()["operation_reported"]


def test_a_retry_that_succeeds_completes_the_receipt(receipts):
    check, receipt, sent, _ = receipts
    hindsight = Hindsight("failed", "pending", "completed")
    check(hindsight)
    check(hindsight, T0 + dt.timedelta(minutes=1))
    assert receipt()["operation_status"] == "pending"
    assert check(hindsight, T0 + dt.timedelta(minutes=2)) == 0
    assert receipt()["operation_status"] == "completed" and receipt()["operation_retries"] == 1
    assert sent == []


def test_a_rejected_retry_is_asked_again_next_pass(receipts):
    check, receipt, _, logs = receipts
    hindsight = Hindsight("failed", retry_status=500)
    check(hindsight)
    check(hindsight, T0 + dt.timedelta(seconds=1))
    assert len(hindsight.retries) == 2
    assert "operation_retries" not in receipt()
    assert any("retry not accepted" in line for line in logs)


def test_an_operation_pending_for_a_day_is_reported_once(receipts):
    check, _, sent, _ = receipts
    hindsight = Hindsight("pending")
    check(hindsight, T0 + dt.timedelta(hours=23))
    assert sent == []
    check(hindsight, T0 + dt.timedelta(hours=25))
    check(hindsight, T0 + dt.timedelta(hours=26))
    assert len(sent) == 1 and "still pending" in sent[0]
    assert hindsight.retries == []  # its sub-operation is not deferred


def test_a_stalled_operation_whose_sub_operation_hindsight_deferred_is_run_now(receipts):
    check, receipt, _, _ = receipts
    hindsight = Hindsight("pending", child_retry_at=(T0 + dt.timedelta(days=10)).isoformat())
    check(hindsight, T0 + dt.timedelta(hours=1))
    assert hindsight.retries == []  # Hindsight's own schedule is left alone for a day
    check(hindsight, T0 + dt.timedelta(hours=25))
    assert hindsight.retries == [hindsight_save.API_URL +
                                 "/v1/default/banks/podcast-addict/operations/op-child/retry"]
    assert receipt()["operation_retries"] == 1
    check(hindsight, T0 + dt.timedelta(hours=25, minutes=5))
    assert len(hindsight.retries) == 1


def test_an_operation_hindsight_does_not_know_is_reported(receipts):
    check, receipt, sent, _ = receipts
    check(Hindsight(404))
    assert receipt()["operation_status"] == "missing"
    assert len(sent) == 1 and "no record" in sent[0]


def test_hindsight_down_changes_nothing(receipts):
    check, receipt, sent, logs = receipts
    before = receipt()
    assert check(Hindsight(ConnectionRefusedError("down"))) == 1
    assert receipt() == before and sent == []
    assert any("could not check" in line for line in logs)


def test_a_receipt_without_an_operation_is_left_alone(receipts, tmp_path):
    check, _, _, _ = receipts
    (tmp_path / "receipts" / "a.json").write_text(json.dumps({"skipped": "x"}))
    hindsight = Hindsight("completed")
    hindsight.get = lambda url, timeout: pytest.fail("asked about a skipped receipt")
    assert check(hindsight) == 0


class Deletions:
    def __init__(self, *answers):
        self.answers, self.urls = list(answers), []

    def __call__(self, url, timeout):
        self.urls.append(url)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer, "{}"


def _replacing(tmp_path, *documents):
    path = tmp_path / "receipts" / "a.json"
    receipt = json.loads(path.read_text())
    receipt["replaces_documents"] = list(documents)
    path.write_text(json.dumps(receipt))


def test_earlier_downloads_are_removed_from_hindsight_only_once_the_new_one_is_complete(
        receipts, tmp_path):
    check, receipt, _, _ = receipts
    _replacing(tmp_path, "podcast:old1", "podcast:old2")
    deletions = Deletions(200, 404)
    hindsight = Hindsight("processing", "completed")

    def run(at=T0):
        return hindsight_save.check_operations(get=hindsight.get, post=hindsight.post,
                                               delete=deletions, send=print, now=at)

    assert run() == 1
    assert deletions.urls == []
    assert run() == 0
    assert [u.rsplit("/", 1)[1] for u in deletions.urls] == ["podcast%3Aold1", "podcast%3Aold2"]
    assert receipt()["replaced_documents_deleted"] == ["podcast:old1", "podcast:old2"]
    hindsight.get = lambda url, timeout: pytest.fail("asked again")
    assert run() == 0 and len(deletions.urls) == 2


def test_a_removal_that_fails_is_tried_again(receipts, tmp_path):
    _, receipt, _, logs = receipts
    _replacing(tmp_path, "podcast:old")
    deletions = Deletions(ConnectionRefusedError("down"), 500, 200)
    hindsight = Hindsight("completed")
    for expected in (1, 1, 0):
        assert hindsight_save.check_operations(get=hindsight.get, post=hindsight.post,
                                               delete=deletions, send=print, now=T0) == expected
    assert receipt()["replaced_documents_deleted"] == ["podcast:old"]
    assert sum("could not remove replaced document" in line for line in logs) == 2


def test_a_receipt_never_removes_its_own_document(receipts, tmp_path):
    _, _, _, _ = receipts
    _replacing(tmp_path, "podcast:aa")
    deletions = Deletions(200)
    hindsight = Hindsight("completed")
    hindsight_save.check_operations(get=hindsight.get, post=hindsight.post, delete=deletions,
                                    send=print, now=T0)
    assert deletions.urls == []


def test_the_replaced_downloads_travel_from_the_transcript_to_the_receipt(tmp_path, monkeypatch):
    from transcript import Transcript
    monkeypatch.setattr(hindsight_save, "log", lambda line: None)
    monkeypatch.setattr(hindsight_save, "QUEUE", DurableQueue(
        tmp_path / "pending", tmp_path / "receipts", print))
    transcript = Transcript(tmp_path / "ep.json", {
        "title": "Ep", "audio_sha256": "new", "replaces_audio_sha256": ["old"]},
        [{"start": 0.0, "end": 1.0, "text": "hi"}])
    transcript.save_raw()

    def accept(url, body, timeout):
        return 200, json.dumps({"success": True, "operation_id": json.loads(body)["operation_id"]})

    assert hindsight_save.retain(transcript.md_path, transcript.json_path, post=accept)
    receipt, = [json.loads(p.read_text()) for p in (tmp_path / "receipts").iterdir()]
    assert receipt["document_id"] == "podcast:new"
    assert receipt["replaces_documents"] == ["podcast:old"]
    assert receipt["title"] == "Ep"
