#!/usr/bin/env python3
"""Queue completed podcast transcripts for durable retention in local Hindsight.

The transcript is explicitly labelled as external source material. A stable document_id
based on the audio SHA-256 makes retries idempotent; a content-derived operation UUID
makes an identical async submission idempotent while allowing a revised transcript to
replace the same Hindsight document.

Pending requests are persisted before network I/O. Accepted requests move to receipts/.
Hindsight extracts facts later, and a failed extraction stays failed: check_operations()
follows every accepted operation until Hindsight reports it completed, asks Hindsight to retry
failed ones with growing gaps, and notifies the owner once if one keeps failing or stalls.
Once a re-download of an Episode is complete, it removes the earlier downloads' documents.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

import notify
from durable_queue import DurableQueue
from transcript import Transcript, is_clean_path, json_path_for

ROOT = pathlib.Path(os.environ.get("PA_ROOT", "~/podcast-transcripts")).expanduser()
API_URL = os.environ.get("PA_HINDSIGHT_URL", "http://127.0.0.1:8888").rstrip("/")
BANK_ID = os.environ.get("PA_HINDSIGHT_BANK", "podcast-addict")
TIMEOUT = int(os.environ.get("PA_HINDSIGHT_TIMEOUT", "30"))
PENDING = ROOT / "hindsight-pending"
RECEIPTS = ROOT / "hindsight-receipts"
LOG_PATH = ROOT / "logs" / "hindsight.log"
# Retries of a failed extraction are spaced 10 min, 1 h, 6 h, then daily, without end:
# most failures (rate limits, a misconfigured model) clear up on their own or after a fix.
RETRY_DELAYS = (600, 3600, 6 * 3600, 24 * 3600)
REPORT_AFTER_RETRIES = 3
STALL_SECONDS = 24 * 3600

# Prepended to every retained transcript. audio_cleanup.py compares the stored document
# against PROVENANCE + clean transcript before it deletes any audio.
PROVENANCE = (
    "EXTERNAL SOURCE MATERIAL — AUTOMATIC PODCAST TRANSCRIPT.\n"
    "The following words were spoken by podcast participants and transcribed by ASR. "
    "They are not statements by the user or Hermes. Preserve claims as attributed, "
    "potentially fallible external-source claims; do not convert them into user facts.\n\n"
)


def log(message):
    line = f"{dt.datetime.now().isoformat(timespec='seconds')} {message}"
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a") as f:
        f.write(line + "\n")


def load_transcript(md_path, json_path=None):
    md_path = pathlib.Path(md_path).resolve()
    content = md_path.read_text(encoding="utf-8")
    meta = {}
    sidecar = pathlib.Path(json_path).resolve() if json_path else json_path_for(md_path)
    if sidecar.exists():
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            meta = data.get("meta", data) if isinstance(data, dict) else {}
        except Exception as exc:
            log(f"WARNING could not parse sidecar {sidecar}: {exc}")

    audio_sha = str(meta.get("audio_sha256") or "").strip()
    content_sha = hashlib.sha256(content.encode()).hexdigest()
    source_key = audio_sha or content_sha
    document_id = f"podcast:{source_key}"
    operation_id = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                  f"hindsight://{BANK_ID}/{document_id}/{content_sha}"))

    title = str(meta.get("title") or md_path.stem)
    show = str(meta.get("show") or "")
    context = (
        f"Externally sourced podcast transcript. Show: {show or 'unknown'}. "
        f"Episode/title: {title}. ASR model: {meta.get('model', 'unknown')}. "
        "Speakers are podcast participants, not the user and not Hermes."
    )
    metadata = {
        "source": "podcast_transcript",
        "source_app": str(meta.get("source_app") or "Podcast Addict"),
        "source_device": str(meta.get("source_device") or ""),
        "source_path": str(meta.get("source_path") or ""),
        "title": title,
        "show": show,
        "description": str(meta.get("description") or "")[:12000],
        "publisher_artist": str(meta.get("publisher_artist") or ""),
        "publisher_date": str(meta.get("publisher_date") or ""),
        "source_file": str(meta.get("source_file") or ""),
        "audio_sha256": audio_sha,
        "file_bytes": str(meta.get("file_bytes") or ""),
        "audio_duration_seconds": str(meta.get("audio_duration") or ""),
        "received_at": str(meta.get("received_at") or ""),
        "completed_at": str(meta.get("completed_at") or ""),
        "published_at": str(meta.get("published_at") or ""),
        "feed_url": str(meta.get("feed_url") or ""),
        "episode_url": str(meta.get("episode_url") or ""),
        "transcript_path": str(md_path),
        "asr_model": str(meta.get("model") or ""),
        "language": str(meta.get("language") or ""),
        "transcribed_at": str(meta.get("transcribed_at") or ""),
        "replaces_audio_sha256": ",".join(meta.get("replaces_audio_sha256") or []),
    }
    ads_path = Transcript(sidecar).ads_path
    if is_clean_path(md_path) and ads_path.exists():
        try:
            ads = json.loads(ads_path.read_text(encoding="utf-8"))
            metadata.update({
                "transcript_cleaner": f"{ads.get('provider', '')}/{ads.get('model', '')}".strip("/"),
                "ads_segments_removed": str(ads.get("segments_removed", "")),
                "ads_seconds_removed": str(ads.get("seconds_removed", "")),
                "ads_manifest_path": str(ads_path),
            })
        except Exception as exc:
            log(f"WARNING could not parse ad manifest {ads_path}: {exc}")
    return {
        "items": [{
            "content": PROVENANCE + content,
            "context": context,
            "timestamp": "unset",
            "document_id": document_id,
            "update_mode": "replace",
            "tags": ["source:podcast", "source:podcast-addict"],
            "observation_scopes": "shared",
            "metadata": metadata,
        }],
        "async": True,
        "operation_id": operation_id,
    }, document_id, operation_id, content_sha


QUEUE = DurableQueue(PENDING, RECEIPTS, log)


def pending_name(document_id):
    return hashlib.sha256(document_id.encode()).hexdigest()[:24] + ".json"


def queue(md_path, json_path=None):
    payload, document_id, operation_id, content_sha = load_transcript(md_path, json_path)
    replaced = payload["items"][0]["metadata"]["replaces_audio_sha256"]
    envelope = {
        "queued_at": dt.datetime.now().isoformat(timespec="seconds"),
        "document_id": document_id,
        "operation_id": operation_id,
        "content_sha256": content_sha,
        "replaces_documents": [f"podcast:{s}" for s in replaced.split(",") if s],
        "payload": payload,
    }
    path = QUEUE.enqueue(pending_name(document_id), envelope)
    log(f"queued document={document_id} operation={operation_id} pending={path.name}")
    return path


def http_get(url, timeout):
    """GET; returns (status, response text)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def http_delete(url, timeout):
    """DELETE; returns (status, response text)."""
    request = urllib.request.Request(url, method="DELETE")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def http_post(url, body, timeout):
    """POST JSON bytes; returns (status, response text). The only network call here."""
    request = urllib.request.Request(url, data=body,
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def submit(envelope, post=http_post):
    """Send one pending retain request. Returns its Receipt, or None to keep it pending."""
    body = json.dumps(envelope["payload"], ensure_ascii=False).encode("utf-8")
    url = f"{API_URL}/v1/default/banks/{BANK_ID}/memories"
    try:
        status, raw = post(url, body, TIMEOUT)
        result = json.loads(raw)
        if status != 200 or not result.get("success"):
            raise RuntimeError(f"unexpected response {status}: {raw[:500]}")
    except (OSError, ValueError, RuntimeError, AttributeError) as exc:
        log(f"ERROR retain submission kept pending document={envelope['document_id']}: {exc}")
        return None

    log(f"accepted document={envelope['document_id']} operation="
        f"{result.get('operation_id') or result.get('operation_ids')}")
    items = envelope["payload"].get("items") or [{}]
    return {
        "accepted_at": dt.datetime.now().isoformat(timespec="seconds"),
        "title": str(items[0].get("metadata", {}).get("title") or ""),
        "document_id": envelope["document_id"],
        "content_sha256": envelope["content_sha256"],
        "request_operation_id": envelope["operation_id"],
        "replaces_documents": envelope.get("replaces_documents", []),
        "response": result,
    }


def retain(md_path, json_path=None, *, post=http_post):
    """Queue one transcript for Retention and try to deliver it (and anything older).
    True when this transcript was accepted; False leaves it queued for a later flush."""
    path = queue(md_path, json_path)
    flush(post)
    return not path.exists()


def flush(post=http_post):
    total = len(QUEUE.pending())
    pending = QUEUE.drain(lambda envelope: submit(envelope, post))
    log(f"flush complete submitted={total - pending} pending={pending}")
    return 1 if pending else 0


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _parse_time(text):
    when = dt.datetime.fromisoformat(text)
    return when if when.tzinfo else when.astimezone()


def _report(receipt, why, send):
    if receipt.get("operation_reported"):
        return
    name = receipt.get("title") or receipt["document_id"]
    send(f"Hindsight has not saved the podcast transcript '{name}': {why} "
         f"Operation {receipt['request_operation_id']}. It is retried daily.", log)
    receipt["operation_reported"] = _now().isoformat(timespec="seconds")


def _undeleted(receipt):
    """Documents of earlier downloads of this Episode still to be removed from Hindsight."""
    done = receipt.get("replaced_documents_deleted") or []
    return [d for d in receipt.get("replaces_documents") or []
            if d not in done and d != receipt["document_id"]]


def _delete_replaced(receipt, delete):
    """Remove the earlier downloads' documents, now that this one is complete. A document
    already gone counts as removed; any other answer is tried again next pass."""
    for document in _undeleted(receipt):
        url = (f"{API_URL}/v1/default/banks/{BANK_ID}/documents/"
               f"{urllib.parse.quote(document, safe='')}")
        try:
            status, raw = delete(url, TIMEOUT)
        except OSError as exc:
            status, raw = None, str(exc)
        if status in (200, 404):
            receipt.setdefault("replaced_documents_deleted", []).append(document)
            log(f"removed replaced document={document} (status {status}); "
                f"the Episode is now document={receipt['document_id']}")
        else:
            log(f"ERROR could not remove replaced document={document}: {status} {raw[:300]}")


def check_operation(receipt, *, get=http_get, post=http_post, delete=http_delete,
                    send=notify.send, now=None):
    """Follow one accepted retention. Returns the updated Receipt, or None when nothing
    changed. Never raises for a Hindsight that is down: it is asked again next pass."""
    now = now or _now()
    op_id = receipt["request_operation_id"]
    operations = f"{API_URL}/v1/default/banks/{BANK_ID}/operations"
    base = f"{operations}/{op_id}"
    try:
        status, raw = get(base, TIMEOUT)
        if status == 404:
            op = {"status": "missing", "error_message": "Hindsight has no such operation."}
        elif status != 200:
            raise RuntimeError(f"unexpected response {status}: {raw[:300]}")
        else:
            op = json.loads(raw)
    except (OSError, ValueError, RuntimeError) as exc:
        log(f"ERROR could not check operation={op_id} document={receipt['document_id']}: {exc}")
        return None

    state = op.get("status")
    before = json.loads(json.dumps(receipt))
    receipt["operation_status"] = state
    retries = int(receipt.get("operation_retries", 0))
    if state == "completed":
        receipt.pop("operation_next_retry_at", None)
        if before.get("operation_status") != "completed":
            log(f"operation completed document={receipt['document_id']} retries={retries}")
        _delete_replaced(receipt, delete)
    elif state in ("failed", "cancelled"):
        receipt["operation_error"] = str(op.get("error_message") or "")[:2000]
        due = receipt.get("operation_next_retry_at")
        if retries >= REPORT_AFTER_RETRIES:
            _report(receipt, f"fact extraction failed {retries + 1} times, last with: "
                    f"{receipt['operation_error'][:300]}", send)
        if (due is None or now >= _parse_time(due)) and _retry(base, post):
            _retried(receipt, now, f"failed: {receipt['operation_error'][:300]}")
    elif state == "missing":
        _report(receipt, "Hindsight has no record of the operation.", send)
    elif now - _parse_time(receipt["accepted_at"]) > dt.timedelta(seconds=STALL_SECONDS):
        _report(receipt, f"the operation is still {state} a day after it was accepted.", send)
        due = receipt.get("operation_next_retry_at")
        if due is None or now >= _parse_time(due):
            # Hindsight backs off a sub-operation that hit errors, sometimes for weeks.
            # A retry runs a deferred one now.
            deferred = [child["operation_id"] for child in op.get("child_operations") or []
                        if child.get("status") == "pending"
                        and _deferred(f"{operations}/{child['operation_id']}", get, now)]
            if deferred and all([_retry(f"{operations}/{c}", post) for c in deferred]):
                _retried(receipt, now, f"{state}, sub-operations deferred: {', '.join(deferred)}")
    return receipt if receipt != before else None


def _deferred(url, get, now):
    """True when Hindsight has put the operation off until a time still ahead."""
    try:
        status, raw = get(url, TIMEOUT)
        later = json.loads(raw).get("next_retry_at") if status == 200 else None
        return bool(later) and _parse_time(later) > now
    except (OSError, ValueError, AttributeError) as exc:
        log(f"ERROR could not check sub-operation {url}: {exc}")
        return False


def _retry(url, post):
    try:
        status, raw = post(url + "/retry", b"{}", TIMEOUT)
        if status != 200 or not json.loads(raw).get("success"):
            raise RuntimeError(f"unexpected response {status}: {raw[:300]}")
        return True
    except (OSError, ValueError, RuntimeError, AttributeError) as exc:
        log(f"ERROR retry not accepted {url}: {exc}")
        return False


def _retried(receipt, now, why):
    retries = int(receipt.get("operation_retries", 0))
    delay = RETRY_DELAYS[min(retries, len(RETRY_DELAYS) - 1)]
    receipt["operation_retries"] = retries + 1
    receipt["operation_next_retry_at"] = (
        now + dt.timedelta(seconds=delay)).isoformat(timespec="seconds")
    log(f"retried operation={receipt['request_operation_id']} "
        f"document={receipt['document_id']} attempt={retries + 1}: {why}")


def check_operations(*, get=http_get, post=http_post, delete=http_delete, send=notify.send,
                     now=None):
    """Follow up every Receipt whose operation has not completed. Returns how many are
    still unfinished."""
    unfinished = 0
    receipts = sorted(QUEUE.receipts_dir.glob("*.json")) if QUEUE.receipts_dir.exists() else []
    for path in receipts:
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log(f"ERROR unreadable receipt {path.name}: {exc}")
            continue
        if "request_operation_id" not in receipt or (
                receipt.get("operation_status") == "completed" and not _undeleted(receipt)):
            continue
        updated = check_operation(receipt, get=get, post=post, delete=delete, send=send,
                                  now=now)
        if updated is not None:
            QUEUE.write_receipt(path.name, updated)
        if receipt.get("operation_status") != "completed" or _undeleted(receipt):
            unfinished += 1
    if unfinished:
        log(f"operations check: {unfinished} not completed yet")
    return unfinished


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("transcript", nargs="?")
    ap.add_argument("--json", dest="json_path")
    ap.add_argument("--flush", action="store_true")
    ap.add_argument("--check", action="store_true",
                    help="follow up accepted operations: retry failed ones, report stuck ones")
    args = ap.parse_args()
    if args.transcript:
        queue(args.transcript, args.json_path)
    if args.check:
        check_operations()
    if args.transcript or args.flush:
        return flush()
    if not args.check:
        ap.error("provide TRANSCRIPT, --flush or --check")
    return 0


if __name__ == "__main__":
    sys.exit(main())
