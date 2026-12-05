"""Send the owner a short message through `hermes send`. Used by ingest.py (a failed Episode)
and hindsight_save.py (a retention Hindsight could not finish)."""
import os
import subprocess

TARGET = os.environ.get("PA_NOTIFY_TARGET", "telegram").strip()
HERMES = (os.environ.get("PA_NOTIFY_HERMES") or os.environ.get("PA_CLEAN_HERMES")
          or os.path.expanduser("~/.local/bin/hermes"))


def send(message, log=print):
    """Deliver one message. Never raises; returns True only when Hermes accepted it.
    An empty PA_NOTIFY_TARGET turns notifications off."""
    if not TARGET:
        return False
    try:
        proc = subprocess.run([HERMES, "send", "--to", TARGET, "-q", message],
                              capture_output=True, text=True, timeout=90)
    except Exception as exc:
        log(f"notification not sent: {exc}")
        return False
    if proc.returncode:
        log(f"notification not sent rc={proc.returncode}: "
            f"{(proc.stderr or proc.stdout).strip()[-300:]}")
        return False
    return True
