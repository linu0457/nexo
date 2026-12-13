"""Small, careful helpers for the key files (keys.txt, keys_inbox.txt, keys_used.txt, keys_igang.txt ...).

Windows now and then refuses to open a file for a moment: the antivirus is scanning it, another program has it open, or two programs
touch it in the same instant. It shows up as  OSError: [Errno 22] Invalid argument: 'keys.txt'  (or Permission denied) although nothing is
wrong. These helpers try again a few times before they give up, so a hiccup of a second does not stop a refill half way. A file that does
not exist (or any other real error) is NOT retried - it is reported at once, exactly as before."""
import errno
import time
from pathlib import Path

TRANSIENT_ERRNO = {errno.EACCES, errno.EPERM, errno.EINVAL, errno.EBUSY}
TRANSIENT_WINERROR = {5, 32, 33, 87}     # access denied, sharing violation, lock violation, invalid parameter
TRIES = 12
sleep = time.sleep


def transient(e):
    return e.errno in TRANSIENT_ERRNO or getattr(e, "winerror", None) in TRANSIENT_WINERROR


def retry(fn, tries=None):
    tries = tries or TRIES
    for n in range(tries):
        try:
            return fn()
        except OSError as e:
            if n == tries - 1 or not transient(e):
                raise
            sleep(min(0.15 * (n + 1), 1.5))


def read_text(path):
    return retry(lambda: Path(path).read_text(encoding="utf-8"))


def write_text(path, text):
    return retry(lambda: Path(path).write_text(text, encoding="utf-8"))


def append_text(path, text):
    def go():
        with Path(path).open("a", encoding="utf-8") as f:
            f.write(text)
    return retry(go)


def read_bytes(path):
    return retry(lambda: Path(path).read_bytes())


def write_bytes(path, data):
    return retry(lambda: Path(path).write_bytes(data))
