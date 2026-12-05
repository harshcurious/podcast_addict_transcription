"""A crash-safe retry queue kept as one JSON file per job.

    pending/<name>.json          work that has not been accepted downstream yet
    receipts/<name>.json         proof that it was; written when a handler succeeds
    pending/<name>.json.corrupt  a job file that is not valid JSON, kept for inspection

A job is on disk before any work starts and stays there until its Receipt is written, so
a crash at any point leaves it to be retried by the next drain. A job whose Receipt already
exists is not handled again; only its pending file is removed. Standard library only.
"""
import json
import os
import pathlib
import tempfile
import time

STALE_TEMP_SECONDS = 3600


class DurableQueue:
    def __init__(self, pending_dir, receipts_dir, log=print):
        self.pending_dir = pathlib.Path(pending_dir)
        self.receipts_dir = pathlib.Path(receipts_dir)
        self._log = log

    def enqueue(self, filename, envelope):
        """Persist a job. A job enqueued again under the same filename replaces the old one.

        Any Receipt under that name is removed first: new work for the same key has not
        been accepted yet, so the old acceptance must not make drain() skip it. The order
        matters: a crash after the write, with the old Receipt still present, would lose it.
        """
        (self.receipts_dir / filename).unlink(missing_ok=True)
        return self._write(self.pending_dir / filename, envelope)

    def pending(self):
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        self._remove_stale_temps()
        return sorted(self.pending_dir.glob("*.json"))

    def drain(self, handler):
        """Offer every pending job to `handler(envelope)`.

        The handler returns a Receipt dict when the job is done, or None to leave it
        pending. An exception counts as None and does not stop the drain.
        Returns how many jobs are still pending.
        """
        still_pending = 0
        for path in self.pending():
            if (self.receipts_dir / path.name).exists():
                # Accepted on an earlier drain; only removing the pending file was lost.
                path.unlink(missing_ok=True)
                continue
            try:
                envelope = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                self._quarantine(path, exc)
                continue
            except OSError as exc:
                self._log(f"ERROR job {path.name} kept pending: {exc!r}")
                still_pending += 1
                continue
            try:
                receipt = handler(envelope)
            except Exception as exc:
                self._log(f"ERROR job {path.name} kept pending: {exc!r}")
                receipt = None
            if receipt is None:
                still_pending += 1
                continue
            self._write(self.receipts_dir / path.name, receipt)
            path.unlink(missing_ok=True)
        return still_pending

    def write_receipt(self, filename, receipt):
        """Replace a Receipt atomically, for a stage that records follow-up state on it."""
        return self._write(self.receipts_dir / filename, receipt)

    def _quarantine(self, path, exc):
        target = path.with_name(path.name + ".corrupt")
        os.replace(path, target)
        self._log(f"ERROR job {path.name} is not valid JSON ({exc}); moved to {target.name}")

    def _remove_stale_temps(self):
        """Delete temp files left by a crash. Recent ones may belong to a write in progress."""
        cutoff = time.time() - STALE_TEMP_SECONDS
        for directory in (self.pending_dir, self.receipts_dir):
            for tmp in directory.glob(".*.tmp") if directory.exists() else ():
                try:
                    if tmp.stat().st_mtime < cutoff:
                        tmp.unlink()
                except OSError:
                    pass

    @staticmethod
    def _write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path
