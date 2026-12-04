"""Episode intake: everything between an Upload arriving and its audio being transcribed.

Owns the staged/inbox/archive directories, the Sidecar files, the dedupe Ledger
(seen.json) and the state of each queued job. Callers never touch those files directly.

Standard library only, so it needs no third-party packages in the project environment.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

# Held by the archive cleanup while it deletes archived audio; see Intake._archive_lock.
ARCHIVE_LOCK = "audio-cleanup.lock"

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac", ".mp4", ".m4b",
             ".wma", ".webm"}
_NOT_AUDIO = (".json", ".done", ".part", ".failed")


class UnsupportedAudio(ValueError):
    """The Upload's file name does not have an audio extension."""


@dataclass(frozen=True)
class Accepted:
    status: str  # "queued" | "staged_until_completion" | "duplicate"
    name: str
    show: str
    sha256: str
    existing: dict | None = None  # Ledger entry, for duplicates


@dataclass(frozen=True)
class Completed:
    status: str  # "queued_after_completion" | "already_queued" | "already_processed" | "not_found"
    name: str
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Job:
    name: str
    audio_path: str
    meta_path: str
    meta: dict


def safe_name(raw):
    name = os.path.basename(urllib.parse.unquote(raw or "")).strip()
    name = re.sub(r"[^\w\s.\-()&',\[\]+]", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "episode.mp3"
    if not os.path.splitext(name)[1]:
        name += ".mp3"
    return name[:180]


def show_from_name(name):
    """Podcast Addict names files either '<Show> - <Episode>.mp3' or the remote filename."""
    stem = os.path.splitext(name)[0]
    m = re.match(r"^(.+?)\s+[-–]\s+.+$", stem)
    if m and len(m.group(1)) < 80:
        return m.group(1).strip()
    return ""


def show_from_path(phone_path):
    """Derive the show folder from Podcast Addict's .../podcast/<show>/<file> path."""
    if not phone_path:
        return ""
    normalized = urllib.parse.unquote(phone_path).replace("\\", "/").rstrip("/")
    parent = os.path.basename(os.path.dirname(normalized)).strip()
    return parent[:160] if parent.lower() not in ("", "podcast") else ""


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _read_json(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path, data, indent=None):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=indent)
    os.replace(tmp, path)


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unique_name(name, digest):
    """A name that cannot collide with the copy already queued under `name`."""
    stem, ext = os.path.splitext(name)
    return f"{stem} [{digest[:8]}]{ext}"


class Intake:
    def __init__(self, root, *, keep_audio=True, require_completed=False, now=_now):
        self.root = str(root)
        self.keep_audio = keep_audio
        self.require_completed = require_completed
        self._now = now
        self._inbox = os.path.join(self.root, "inbox")
        self._staged = os.path.join(self.root, "staged")
        self._archive = os.path.join(self.root, "archive")
        self._ledger = os.path.join(self.root, "seen.json")
        self._lock = threading.Lock()
        self._running = set()  # names claimed by next_job() and not yet finish()ed
        for d in (self._inbox, self._staged, self._archive):
            os.makedirs(d, exist_ok=True)

    # -- Uploads ---------------------------------------------------------------------

    def accept(self, payload, *, raw_name, show_hint="", phone_path="", original_name=None,
               fields=None):
        """Store one Upload. Returns Accepted; raises UnsupportedAudio for non-audio names.

        `fields` are extra Sidecar entries the caller extracted from the request
        (source_app, feed_url, ...). They are stored as given.

        A file already waiting under the same name is decided by its contents: identical
        bytes are ignored (the Upload is a duplicate); different bytes replace it. A copy
        that the worker is transcribing right now is never replaced; the new Upload is
        stored under a name with the first eight digits of its SHA-256 instead.
        """
        name = safe_name(raw_name or "episode.mp3")
        if os.path.splitext(name)[1].lower() not in AUDIO_EXT:
            raise UnsupportedAudio(name)
        show = (show_hint or "").strip() or show_from_path(phone_path) or show_from_name(name)
        digest = hashlib.sha256(payload).hexdigest()
        with self._lock:
            seen = _read_json(self._ledger)
            if digest in seen:
                return Accepted("duplicate", name, show, digest, seen[digest])
            clashes = {p: _sha256_file(p) for p in self._queued_copies(name)}
            if digest in clashes.values():
                entry = {"name": name, "at": self._now()}
                seen[digest] = entry
                _write_json(self._ledger, seen, indent=1)
                return Accepted("duplicate", name, show, digest, entry)
            if clashes:
                if name in self._running:
                    name = _unique_name(name, digest)
                else:
                    for path, old in clashes.items():
                        _unlink(path)
                        _unlink(path + ".json")
                        seen.pop(old, None)
            target = self._staged if self.require_completed else self._inbox
            dest = os.path.join(target, name)
            tmp = dest + ".part"
            with open(tmp, "wb") as f:
                f.write(payload)
            meta = {"sha256": digest, "show": show, "received_at": self._now(),
                    "bytes": len(payload), "original_name": original_name or name,
                    "source_path": phone_path, **(fields or {})}
            # Sidecar first: the worker only looks for audio, so it never sees an
            # Episode whose Sidecar is missing.
            _write_json(dest + ".json", meta)
            os.replace(tmp, dest)
            seen[digest] = {"name": name, "at": meta["received_at"]}
            _write_json(self._ledger, seen, indent=1)
        status = "staged_until_completion" if self.require_completed else "queued"
        return Accepted(status, name, show, digest)

    def complete(self, raw_name, *, completed_at="", source=""):
        """Release a staged Episode to the queue once the phone reports it was played.

        Same-name rules as `accept`: identical audio already queued makes the staged copy
        redundant; different audio replaces the queued copy unless the worker is on it.
        """
        name = safe_name(raw_name)
        staged_path = os.path.join(self._staged, name)
        with self._lock:
            if not os.path.exists(staged_path):
                if os.path.exists(os.path.join(self._inbox, name)):
                    return Completed("already_queued", name)
                if os.path.exists(os.path.join(self._archive, name)):
                    return Completed("already_processed", name)
                return Completed("not_found", name)
            meta = _read_json(staged_path + ".json")
            meta["completed_at"] = completed_at.strip() or self._now()
            meta["completion_source"] = (source.strip() or "Tasker")[:100]
            digest = meta.get("sha256") or _sha256_file(staged_path)
            seen = _read_json(self._ledger)
            final = name
            queued_path = os.path.join(self._inbox, final)
            if os.path.exists(queued_path):
                old = _sha256_file(queued_path)
                if old == digest:
                    _unlink(staged_path)
                    _unlink(staged_path + ".json")
                    return Completed("already_queued", name)
                if name in self._running:
                    final = _unique_name(name, digest)
                    queued_path = os.path.join(self._inbox, final)
                else:
                    _unlink(queued_path)
                    _unlink(queued_path + ".json")
                    seen.pop(old, None)
            _write_json(queued_path + ".json", meta, indent=2)
            os.replace(staged_path, queued_path)
            _unlink(staged_path + ".json")
            prior = seen.get(digest)
            at = prior.get("at") if isinstance(prior, dict) else None
            seen[digest] = {"name": final, "at": at or meta.get("received_at") or self._now()}
            _write_json(self._ledger, seen, indent=1)
        return Completed("queued_after_completion", final, meta)

    def _queued_copies(self, name):
        """Audio files waiting under `name` in the queue or in staging."""
        paths = (os.path.join(self._inbox, name), os.path.join(self._staged, name))
        return [p for p in paths if os.path.exists(p)]

    # -- Jobs ------------------------------------------------------------------------

    def next_job(self):
        """The oldest-named queued Episode, claimed for the caller, or None.

        One worker only: a claimed Episode stays claimed until `finish` is called for it.
        """
        with self._lock:
            for name in sorted(os.listdir(self._inbox)):
                if name.endswith(_NOT_AUDIO) or os.path.splitext(name)[1].lower() not in AUDIO_EXT:
                    continue
                path = os.path.join(self._inbox, name)
                self._running.add(name)
                return Job(name, path, path + ".json", _read_json(path + ".json"))
        return None

    def finish(self, job, ok):
        """Record the outcome of a job.

        Success archives (or deletes) the audio. Failure keeps the audio as `.failed` and
        releases its digest from the Ledger, so the same Episode can be uploaded again.
        """
        with self._archive_lock(ok and self.keep_audio), self._lock:
            self._running.discard(job.name)
            if ok:
                if self.keep_audio:
                    shutil.move(job.audio_path, os.path.join(self._archive, job.name))
                else:
                    _unlink(job.audio_path)
                _unlink(job.meta_path)
                return
            _unlink(job.meta_path)
            failed_path = job.audio_path + ".failed"
            os.replace(job.audio_path, failed_path)
            digest = job.meta.get("sha256") or _sha256_file(failed_path)
            seen = _read_json(self._ledger)
            if seen.pop(digest, None) is not None:
                _write_json(self._ledger, seen, indent=1)

    def release_old_failures(self):
        """Release Ledger entries still held by `.failed` Episodes. Returns their names.

        Older code kept a failed Episode's digest in the Ledger, so uploading it again
        answered `duplicate`; finish() now releases it when the Episode fails. This applies
        the same rule to failures left behind by the old code. An entry is kept when an
        identical copy of the Episode is queued, staged or archived: it belongs to that copy.
        Only files whose name is still in the Ledger are hashed, so this is cheap once done.
        """
        with self._lock:
            seen = _read_json(self._ledger)
            held = {entry.get("name") for entry in seen.values() if isinstance(entry, dict)}
            released = []
            for entry in sorted(os.listdir(self._inbox)):
                name = entry[:-len(".failed")]
                if not entry.endswith(".failed") or name not in held:
                    continue
                digest = _sha256_file(os.path.join(self._inbox, entry))
                if digest not in seen or self._has_good_copy(name, digest):
                    continue
                del seen[digest]
                released.append(name)
            if released:
                _write_json(self._ledger, seen, indent=1)
            return released

    def _has_good_copy(self, name, digest):
        for directory in (self._inbox, self._staged, self._archive):
            path = os.path.join(directory, name)
            if os.path.isfile(path) and _sha256_file(path) == digest:
                return True
        return False

    @contextlib.contextmanager
    def _archive_lock(self, archiving):
        """Wait for the archive cleanup before writing into archive/.

        The cleanup (`audio_cleanup.py` on the Pi) holds logs/audio-cleanup.lock while it
        verifies an archived file and deletes it; a file archived under the same name in
        between would be deleted unverified. Taken before `self._lock`, so uploads are not
        held up while the cleanup runs; only the worker waits.
        """
        if not archiving:
            yield
            return
        path = os.path.join(self.root, "logs", ARCHIVE_LOCK)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def status(self):
        def audio(directory, suffix=""):
            return sorted(f[:len(f) - len(suffix)] for f in os.listdir(directory)
                          if f.endswith(suffix)
                          and os.path.splitext(f[:len(f) - len(suffix)])[1].lower() in AUDIO_EXT)
        return {"queue": audio(self._inbox), "staged": audio(self._staged),
                "failed": audio(self._inbox, ".failed")}
