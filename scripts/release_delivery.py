"""Publish a verified local video without overwriting another export or appending a premature song title."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile


def file_sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as reader:
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _sync_dir(path):
    if os.name != "nt":
        try:
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass  # Some mounted filesystems do not support directory fsync.


def _publish_new(staged, target):
    # Both live on the destination filesystem. No 'copy into target' fallback:
    # even an abrupt process exit must never expose a partly copied MP4/JSON.
    if os.name == "nt":
        os.rename(staged, target)  # Windows os.rename refuses an existing target.
    else:
        try:
            os.link(staged, target)
        except FileExistsError:
            raise
        except OSError as exc:
            raise OSError(f"Cannot atomically publish {target.name} on this volume. Choose a local output directory that supports hard links.") from exc
    _sync_dir(target.parent)


def _ledger_spec(target, listing, song):
    if listing is None and song is None:
        return None
    if listing is None or not isinstance(song, str) or not song.strip() or len(song) > 400 or any(ord(c) < 32 or ord(c) == 127 for c in song):
        raise ValueError("Use --produced-list and --song-name together, with a non-empty single-line title.")
    listing = Path(listing)
    if listing.parent.resolve() != target.parent or listing.suffix.lower() != ".txt" or listing.is_symlink():
        raise ValueError("Song list must be a local, non-symlink .txt in the output folder.")
    return {"file": listing.name, "title": song.strip()}


@contextmanager
def _local_lock(key):
    # Keep advisory locks out of the delivery directory. Cooperating writers
    # for the same user+path share a file; process death releases the OS lock.
    digest = hashlib.sha256(os.fsencode(os.path.normcase(str(key)))).hexdigest()
    folder = Path(tempfile.gettempdir()) / ("jss-locks-" + str(getattr(os, "getuid", lambda: "user")()))
    folder.mkdir(mode=0o700, exist_ok=True)
    with (folder / digest).open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if lock.tell() == 0:
                lock.write(b"0"); lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _ledger(target, entry):
    if entry is None:
        return
    if not isinstance(entry, dict) or not isinstance(entry.get("file"), str) or Path(entry["file"]).name != entry["file"]:
        raise ValueError("Invalid receipt song list.")
    path = target.parent / entry["file"]
    _ledger_spec(target, path, entry.get("title"))
    title = entry["title"]
    with _local_lock(path):
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_size > 8 * 1024 * 1024)):
            raise ValueError("Song list is not a regular local UTF-8 text file of a supported size.")
        raw = path.read_bytes() if path.exists() else b""
        text = raw.decode("utf-8-sig")  # fail rather than destroy an unknown encoding
        if title in text.splitlines():
            return
        eol = b"\r\n" if b"\r\n" in raw or (not raw and os.name == "nt") else b"\n"
        separator = eol if text and not text.endswith(("\n", "\r")) else b""
        with tempfile.TemporaryDirectory(prefix=".jss-ledger-", dir=target.parent) as temp:
            staged = Path(temp) / "list"
            with staged.open("xb") as out:
                out.write(raw + separator + title.encode("utf-8") + eol); out.flush(); os.fsync(out.fileno())
            if path.exists():
                os.chmod(staged, path.stat().st_mode & 0o777)
            os.replace(staged, path)
            _sync_dir(target.parent)


class RegistrationPending(ValueError):
    """The video and receipt are committed; retry only the optional text ledger."""
    def __init__(self, result, message):
        self.result = dict(result, songListStatus="pending")
        super().__init__(message)


def deliver(candidate, final, report, *, produced_list=None, song_name=None):
    final = Path(final).absolute()
    candidate = Path(candidate)
    receipt = Path(str(final) + ".receipt.json")
    entry = _ledger_spec(final, produced_list, song_name)
    if final.exists() or receipt.exists():
        raise FileExistsError("Output or its receipt already exists. Choose a new name; use --resume only for a verified prior export.")
    with candidate.open("rb+") as fp:
        os.fsync(fp.fileno())
    result = dict(report, receiptSchema="jss-delivery-1", output=str(final), receipt=str(receipt),
                  outputSha256=file_sha(candidate), outputBytes=candidate.stat().st_size, songList=entry)
    # The receipt is installed first; the complete video is the commit marker.
    # A lone receipt after an OS kill is not a success and never updates the list.
    with tempfile.TemporaryDirectory(prefix=".jss-receipt-", dir=final.parent) as tmp:
        stage = Path(tmp) / "receipt"
        with stage.open("x", encoding="utf-8") as out:
            json.dump(result, out, ensure_ascii=False, indent=2, allow_nan=False); out.write("\n"); out.flush(); os.fsync(out.fileno())
        _publish_new(stage, receipt)
        owner = receipt.stat()
        try:
            _publish_new(candidate, final)
        except BaseException:
            if receipt.exists() and os.path.samestat(receipt.stat(), owner):
                receipt.unlink()  # only the receipt installed by this attempt
            raise
    try:
        _ledger(final, entry)
    except (OSError, UnicodeError, ValueError) as exc:
        raise RegistrationPending(result, f"已验收并保留视频及收据，歌名清单尚未更新：{exc}。修复清单后运行 release_delivery.py --resume \"{final}\"，无需重新编码。") from exc
    return result


def resume(final):
    final = Path(final).absolute()
    receipt = Path(str(final) + ".receipt.json")
    if final.is_symlink() or not final.is_file() or receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Need the complete video and adjacent verifier receipt; nothing was registered.")
    data = json.loads(receipt.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("receiptSchema") != "jss-delivery-1" or data.get("output") != str(final)
        or data.get("outputBytes") != final.stat().st_size or data.get("outputSha256") != file_sha(final)):
        raise ValueError("Receipt does not match this exact output. Nothing was registered.")
    _ledger(final, data.get("songList"))
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="核验已交付成片，补登记指定歌名（不会重复登记）。")
    parser.add_argument("--resume", type=Path, required=True)
    try:
        print(json.dumps(resume(parser.parse_args().resume), ensure_ascii=False))
    except (ValueError, OSError) as exc:
        parser.exit(2, str(exc) + "\n")
