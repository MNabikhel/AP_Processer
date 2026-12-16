"""Put the OCR models (PP-OCRv4 and PP-OCRv5) where RapidOCR 3 looks for them, so scans are read with two OCR engines,
and check the table finder's model (``capture/table_finder.py``), which AP Coder reads from the bundle's ``models/``
folder.

AP Coder is an offline build: this copies the models from the ``models/`` folder of the offline bundle and
never downloads them. RapidOCR 3 itself is never allowed to download them either (``ap_coder/ops/offline.py``).
Safe to run again: files already there (and intact) are kept.

    python scripts/fetch_models.py            # copy what is missing from the bundle's models/ folder
    python scripts/fetch_models.py --check    # only report; exit 1 if something is missing
    python scripts/fetch_models.py --to DIR   # put them in DIR instead (the offline bundle uses this)
    python scripts/fetch_models.py --table-finder  # developers online: also the table finder, into models/

Downloading from the internet (www.modelscope.cn; a model it fails to give, from its mirror: huggingface.co for the
OCR models, github.com for the table finder, D-205) happens only with the developers' / bundle builder's opt-in,
``AP_ALLOW_INTERNET=1`` (scripts/build_offline_bundle.py sets it itself). A file downloaded is kept only if its SHA-256
is the one pinned for it.

The PP-OCRv4 models (and the angle classifier both engines use) come inside RapidOCR's package: they are checked and
kept, and copied from the bundle only if damaged.
"""

from __future__ import annotations

import argparse
import errno
import functools
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ap_coder.ops import offline  # noqa: E402

BUNDLE_MODELS = ROOT / "models"  # the offline bundle's copy (scripts/build_offline_bundle.py)
TIMEOUT = 60
FIRST_TIMEOUT, LATER_TIMEOUT = 30.0, 10.0  # the launcher's patience for an answer, at the first setup and later starts
# A download that fails on the way (2 of 4 first setups from GitHub's ZIP: "Connection reset by peer") is tried again
# after these waits (seconds): 3 tries in all. A refusal by the server (404, 403) is not tried again.
RETRY_WAITS = (3.0, 10.0)
# A download far too slow to wait for (B-2072: www.modelscope.cn trickled at about 20 KB/s and CI's installer job ran
# out of time): after its first SLOW_AFTER seconds, a file that would take more than SLOW_LIMIT seconds in all at its
# rate so far is given up on, and its mirror tried. Only where another source is left for the file: the last one (the
# mirror, or the site of a file with no mirror) is waited out. 3 minutes lets the largest model (16.6 MB) come at
# 92 KB/s or more (a slow office link's 1 MB/s brings it in 17 s); at 20 KB/s each OCR model would take 4 to 14 minutes.
SLOW_AFTER, SLOW_LIMIT = 30.0, 180.0
sleep = time.sleep  # (tests wait for nothing)
# The models' mirrors (D-205), tried when a model's site fails it, each said in plain words (sites).
MIRRORS = {urlsplit(offline.MIRROR_BASE).hostname or "": "the OCR models' mirror",
           urlsplit(offline.TABLE_FINDER_MIRROR).hostname or "": "the table finder's mirror"}  # fmt: skip


@dataclass
class Result:
    kept: list[str] = field(default_factory=list)
    copied: list[str] = field(default_factory=list)
    copied_in: list[str] = field(default_factory=list)  # copied from the data folder's models folder (copied_in)
    downloaded: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)  # why each download failed, in plain words (plain_reason)
    unreachable: list[str] = field(default_factory=list)  # the hosts that could not be reached at all (unreached)
    failed_hosts: list[str] = field(default_factory=list)  # the hosts a download failed from, once each
    unreadable: list[str] = field(default_factory=list)  # copied in, but could not be read yet (taken next start)

    @property
    def ok(self) -> bool:
        return not self.failed

    def add(self, other: Result) -> Result:
        for name in ("kept", "copied", "copied_in", "downloaded", "failed", "reasons", "unreachable", "failed_hosts",
                     "unreadable"):  # fmt: skip
            getattr(self, name).extend(getattr(other, name))
        return self


class TooSlow(Exception):
    """A download far too slow to wait for while another source is left (SLOW_LIMIT): not tried again there, and its
    site still asked for the next file (it answers, slowly)."""


def plain_reason(exc: BaseException) -> str:
    """Why a download failed, in a few plain words ("the connection dropped"): urllib's own message
    ("URLError: <urlopen error [Errno 104] Connection reset by peer>") means nothing to the pilot tester."""
    text = f"{exc} {getattr(exc, 'reason', '')}".lower()
    if isinstance(exc, TooSlow):
        return "the download was far too slow"
    if isinstance(exc, urllib.error.HTTPError):
        return f"the download site answered {exc.code}"
    if isinstance(exc, ConnectionResetError) or "reset by peer" in text or "10054" in text or "errno 104" in text:
        return "the connection dropped"
    if isinstance(exc, TimeoutError) or "timed out" in text:
        return "the connection timed out"
    if any(s in text for s in ("getaddrinfo", "name or service", "nodename nor servname", "no address", "errno -3",
                               "temporary failure in name resolution", "11001")):  # fmt: skip
        return "this computer couldn't find the download site (no internet?)"
    if "refused" in text or "unreachable" in text or "10061" in text:
        return "this computer couldn't reach the download site"
    if "checksum" in text:
        return "the file that came was damaged"
    if "certificate" in text or "ssl" in text:
        return "the download site's certificate couldn't be checked (a company proxy?)"
    return "the download didn't finish"


def copy_reason(exc: BaseException, source: Path, target: Path) -> str:
    """Why a copy of a model file from ``source`` into the folder ``target`` failed, in plain words, the cause where the
    error tells it: "the copy didn't finish because the disk is full". A file of ``target`` that is there but refused
    (held by another program, or read-only, on Windows) is said as that, not as a folder that cannot be written to.
    Never raises: a file of ``target`` that cannot even be looked at is said as a folder that cannot be written to."""
    named = [Path(f) for f in (getattr(exc, "filename", None), getattr(exc, "filename2", None))
             if isinstance(f, (str, os.PathLike))]  # fmt: skip
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "the copy didn't finish because the disk is full"
    if source in named:
        return "the copy didn't finish because the file could not be read"
    mine = [p for p in named if p.parent == target]
    try:
        there = any(p.exists() for p in mine)
    except OSError:  # (no right to look in the folder: raised on Python 3.11 to 3.13, False on 3.14, said alike)
        there = False
    if there:
        return f"the copy didn't finish because a file in the folder {target} is in use by another program or read-only"
    if mine:
        return f"the copy didn't finish because the folder {target} cannot be written to"
    return "the copy didn't finish"


def sites(hosts: list[str]) -> str:
    """The download sites in plain words, the mirrors last: "www.modelscope.cn or its mirror, huggingface.co"; a mirror
    on its own says whose it is ("the table finder's mirror, github.com")."""
    hosts = list(dict.fromkeys(hosts))
    named, mirrors = [h for h in hosts if h not in MIRRORS], [h for h in hosts if h in MIRRORS]
    if mirrors:
        one = "its mirror" if named else MIRRORS[mirrors[0]]
        what = one if len(mirrors) == 1 else "its mirrors" if named else "the models' mirrors"
        named.append(f"{what}, {' and '.join(mirrors)}")
    return " or ".join(named)


def unreached(exc: BaseException) -> bool:
    """The download site was not reached at all (no answer in time, no such name, refused): a firewall that drops or
    blocks it, or no internet. Every other model from that site would wait as long again, so none is tried (B-554)."""
    return plain_reason(exc) in ("the connection timed out", "this computer couldn't reach the download site") or (
        plain_reason(exc).startswith("this computer couldn't find the download site"))  # fmt: skip


def _retry(exc: BaseException) -> bool:
    """Worth trying again: the connection, not the server's answer (a 5xx is tried again, a 404 is not)."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code == 429
    return isinstance(exc, (OSError, ValueError, TimeoutError)) and not isinstance(exc, PermissionError)


def copy_in_dir() -> Path:
    """The data folder's models/ folder (where the table finder's model is looked for too): IT copies the OCR model
    files there by hand on a network that blocks the model sites; the launcher's setup puts each in place, only if its
    SHA-256 is the pinned one."""
    return offline.table_finder_dirs()[-1]


def copied_in() -> list[str]:
    """The OCR model files in :func:`copy_in_dir`, "name:size:time" each (a file copied there again is another),
    sorted: what a copy from there depends on."""
    names = {m.name for m in offline.ocr_files()}
    try:
        return sorted(f"{p.name}:{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in copy_in_dir().iterdir()
                      if p.name in names)  # fmt: skip
    except OSError:
        return []


def intact(path: Path, model: offline.ModelFile) -> bool:
    return found(path, model) == "intact"


def found(path: Path, model: offline.ModelFile) -> str:
    """What is at ``path`` for ``model``: "intact", "" (nothing), "wrong" (empty, or its SHA-256 differs) or
    "unreadable" (held by another program, or still being copied in, on Windows: not there yet)."""
    try:
        if not path.is_file():
            return ""
        if path.stat().st_size == 0:
            return "wrong"
        return "intact" if not model.sha256 or offline.sha256(path) == model.sha256 else "wrong"
    except OSError:
        return "unreadable"


_told: set[str] = set()  # what was said of a file copied in, in this run (the launcher's setup may look twice)


def _tell(say: Callable[[str], None], line: str) -> None:
    if line not in _told:
        _told.add(line)
        say(line)


def download(url: str, dest: Path, waits: tuple[float, ...] | None = None, timeout: float | None = None,
             elsewhere: bool = False) -> None:  # fmt: skip
    """Fetch ``url`` into ``dest`` (through HTTPS_PROXY when set, as urllib does), tried again after each of
    ``waits`` (default RETRY_WAITS) when the connection fails. With ``elsewhere`` (another source is left for the
    file), one far too slow raises TooSlow (:func:`_copy`); without, it is waited out. Only with the opt-in."""
    if not offline.internet_allowed():
        raise PermissionError(f"offline build: no download without {offline.INTERNET_ENV}=1")
    waits = RETRY_WAITS if waits is None else waits
    for attempt in range(len(waits) + 1):
        try:
            with urllib.request.urlopen(url, timeout=timeout or TIMEOUT) as response, open(dest, "wb") as out:  # noqa: S310
                _copy(response, out, elsewhere)
            return
        except Exception as exc:  # noqa: BLE001 - tried again, then raised as it came
            if attempt >= len(waits) or not _retry(exc):
                raise
            sleep(waits[attempt])


def _copy(response, out, elsewhere: bool) -> None:
    """Copy the download into ``out`` as it comes; with ``elsewhere``, once it has run SLOW_AFTER seconds, a file that
    would take more than SLOW_LIMIT seconds in all at its rate so far raises TooSlow (only when the site says the file's
    length)."""
    size = str(getattr(response, "headers", {}).get("Content-Length") or "")
    length = int(size) if size.isdigit() and elsewhere else 0
    start, got = time.monotonic(), 0
    while chunk := response.read1(1 << 20):
        out.write(chunk)
        got += len(chunk)
        elapsed = time.monotonic() - start
        if length and elapsed >= SLOW_AFTER and elapsed * length / got > SLOW_LIMIT:
            raise TooSlow(f"{got:,} of {length:,} bytes in {elapsed:.0f} s: the whole file would take about "
                          f"{elapsed * length / got / 60:.0f} minutes")  # fmt: skip


def fetch(target: Path, source: Path | None = None, *, online: bool | None = None,
          get: Callable[[str, Path], None] | None = None, say: Callable[[str], None] = print,
          models: tuple[offline.ModelFile, ...] | None = None, log: Callable[[str], None] | None = None,
          waits: tuple[float, ...] | None = None, timeout: float | None = None,
          skip_hosts: set[str] | None = None, also: Path | None = None,
          next_start: bool = False) -> Result:  # fmt: skip
    """Make ``target`` hold every model file of ``models`` (default: both OCR engines'), intact: keep what is there,
    copy from ``source`` (a folder of model files), else from ``also`` (the data folder's models folder), what it
    has, and download the rest only when ``online`` (default:
    only with the ``AP_ALLOW_INTERNET=1`` opt-in): from the model's site, or when that fails (no answer, cut off, far
    too slow, the wrong file) from its mirror (``ModelFile.mirror``, D-205), the same way but waited out however slow;
    a file is kept only if its SHA-256 is the one pinned for it. ``log``: where the error itself goes (the launcher's
    log), the window getting only the plain reason. ``waits`` and ``timeout``: the download's (:func:`download`).
    ``skip_hosts``: the sites already found unreachable in this run (shared between calls, added to): nothing more is
    asked of them. ``next_start``: a copy from ``also`` cut off, or a file there that could not be read yet, is
    taken at the caller's next start (the launcher's, offline), and each such file's line says so; else when is left
    to the caller."""
    skip_hosts = set() if skip_hosts is None else skip_hosts
    online = offline.internet_allowed() if online is None else online
    tries = len(RETRY_WAITS if waits is None else waits) + 1 if get is None else 1
    own_get = get  # (a caller's own, used as it is; else download, far too slow only where another source is left)
    result = Result()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:  # (nothing can be put there: each file failed, said; never a reason to stop)
        result.failed.extend(m.name for m in (offline.ocr_files() if models is None else models))
        result.reasons.append(f"the folder {target} cannot be written to")
        return result
    for model in offline.ocr_files() if models is None else models:
        dest = target / model.name
        if intact(dest, model):
            result.kept.append(model.name)
            continue
        origin = None
        for folder in (source, also):
            if folder is not None and intact(folder / model.name, model):
                origin = folder
                break
            there = found(folder / model.name, model) if folder is not None and folder == also else ""
            if there == "unreadable":  # (copied in: said; taken at the next start only where next_start says so)
                result.unreadable.append(model.name)
                then = ": it is taken at the next start" if next_start else ""
                _tell(say, f"  {model.name} in {folder} could not be read yet{then}.")
            elif there == "wrong":  # (copied in, the wrong file: never put in place)
                _tell(say, f"  {model.name} in {folder} is not the right file (its SHA-256 differs from the one it "
                           "should have): copy it there again.")  # fmt: skip
        if origin is not None:
            urls: list[str | None] = [None]  # (copied from the bundle's folder, or the data folder's)
        elif online:  # a site found unreachable is skipped (said once, for the site: see unreachable)
            urls = [u for u in (model.url, model.mirror) if u and (urlsplit(u).hostname or "") not in skip_hosts]
        else:
            urls = []
        part = dest.with_name(dest.name + ".part")
        for url in urls:
            host = (urlsplit(url).hostname or "") if url else ""
            mirror = url is not None and url == model.mirror
            where = f" from its mirror, {host}" if mirror else f" from {host}" if url and model.mirror else ""
            came = False  # (the download finished: a wrong file is not tried again there)
            try:
                if url is None:
                    shutil.copyfile(origin / model.name, part)
                else:
                    say(f"Downloading {model.name}{where if mirror else ''} ...")
                    elsewhere = url != urls[-1]  # (the last source left is waited out)
                    get = own_get or functools.partial(download, waits=waits, timeout=timeout, elsewhere=elsewhere)
                    get(url, part)
                    came = True
                if not intact(part, model):
                    raise ValueError("the file does not match its checksum")
                os.replace(part, dest)
                done = result.downloaded if url else result.copied if origin == source else result.copied_in
                done.append(model.name)
                if mirror:
                    say(f"  Got {model.name}{where}, checked against its SHA-256.")
                break
            except Exception as exc:  # noqa: BLE001 - report each file and carry on
                reason = plain_reason(exc) if url else copy_reason(exc, origin / model.name, target)
                cut = url is None and origin == also and isinstance(exc, OSError)  # (cut off: taken next start)
                tried = f", tried {tries} times" if url and not came and tries > 1 and _retry(exc) else ""
                tried = "; it is tried again at the next start" if cut and next_start else tried
                if log is None:  # (run on its own: a developer, who reads the error too)
                    say(f"  Couldn't get {model.name}{where}: {reason}{tried} ({type(exc).__name__}: {exc}).")
                else:
                    say(f"  Couldn't get {model.name}{where}: {reason}{tried}.")
                    log(f"  ({model.name}{where}: {type(exc).__name__}: {exc})")
                result.reasons.append(reason)
                if cut:
                    result.unreadable.append(model.name)
                if host and host not in result.failed_hosts:
                    result.failed_hosts.append(host)
                if host and unreached(exc) and host not in skip_hosts:
                    skip_hosts.add(host)
                    result.unreachable.append(host)
            finally:
                try:
                    part.unlink(missing_ok=True)
                except OSError:  # held (an antivirus or a sync tool, on Windows): left; the next try overwrites it
                    pass
        else:  # (offline, every site skipped, or each one failed)
            result.failed.append(model.name)
    return result


def setup(*, online: bool, table_finder: bool, first: bool, say: Callable[[str], None],
          log: Callable[[str], None] | None = None, older: Path | None = None,
          next_start: bool = False) -> Result:  # fmt: skip
    """The launcher's step (scripts/launch.py, ensure_models): the OCR models into RapidOCR's folder, copied from
    the offline bundle's models/ folder (else from ``older``, an older install's RapidOCR models folder), else from
    the data folder's models/ folder (:func:`copy_in_dir`: put there by hand), or downloaded when ``online``; with
    ``table_finder``, the table finder's model too (online only, into the data folder's models/ folder). A first
    setup tries each download 3 times, waiting up to 30 s for an answer; a later start (trying again after a failed
    one) once, 10 s. A site not reached at all is asked for nothing more in this run (on a network that drops it
    silently, the first setup took 10 minutes). ``next_start``: :func:`fetch`'s."""
    waits, timeout = (RETRY_WAITS, FIRST_TIMEOUT) if first else ((), LATER_TIMEOUT)
    skip: set[str] = set()
    result = Result()
    target = offline.model_dir()
    if target is not None:
        source = BUNDLE_MODELS if BUNDLE_MODELS.is_dir() else older
        result.add(fetch(target, source, online=online, say=say, log=log, waits=waits, timeout=timeout,
                         skip_hosts=skip, also=copy_in_dir(), next_start=next_start))  # fmt: skip
    if table_finder and online and offline.table_finder_path() is None:
        folder = offline.table_finder_dirs()[-1]  # the data folder's (a models/ folder in the code is a bundle's)
        result.add(fetch(folder, None, online=True, say=say, log=log, waits=waits, timeout=timeout,
                         models=(offline.table_finder_file(),), skip_hosts=skip))  # fmt: skip
    return result


def came_with_package(name: str) -> bool:
    """The model file ``name`` is part of RapidOCR's own package (the PP-OCRv4 models and the angle classifier are):
    nothing to download."""
    import importlib.metadata

    try:
        return any(Path(str(f)).name == name for f in importlib.metadata.files("rapidocr") or [])
    except importlib.metadata.PackageNotFoundError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Put the OCR models in place, from the offline bundle.")
    parser.add_argument("--check", action="store_true", help="only report what is missing")
    parser.add_argument("--to", help="put the models in this folder (default: RapidOCR's own models folder)")
    parser.add_argument("--from", dest="source", help=f"copy from this folder (default: {BUNDLE_MODELS})")
    parser.add_argument("--offline", action="store_true", help="never download, even with AP_ALLOW_INTERNET=1")
    parser.add_argument("--table-finder", action="store_true",
                        help="also download the table finder (online only)")  # fmt: skip
    args = parser.parse_args(argv)

    table_finder(args)  # reported only: without it line items are read as before
    target = Path(args.to) if args.to else offline.model_dir()
    if target is None:
        print("RapidOCR 3 is not installed: no OCR models to put in place (scans can't be read here).")
        return 0
    if args.check:
        missing = offline.missing_models(target, verify=True)
        for model in missing:
            print(f"Missing: {model.name}")
        print("OCR models: all present." if not missing else f"OCR models: {len(missing)} missing in {target}")
        return 1 if missing else 0

    source = Path(args.source) if args.source else (BUNDLE_MODELS if BUNDLE_MODELS.is_dir() else None)
    online = offline.internet_allowed() and not args.offline
    result = fetch(target, source, online=online)
    parts = [f"{len(result.kept)} already there"]
    if result.copied:
        parts.append(f"{len(result.copied)} copied from {source}")
    if result.downloaded:
        parts.append(f"{len(result.downloaded)} downloaded")
    if result.ok:
        print("OCR models ready: " + ", ".join(parts) + ".")
        return 0
    print(f"OCR models: {len(result.failed)} missing ({', '.join(result.failed)}).")
    if online:
        print("Scans are still read, by one OCR engine. Run python scripts/fetch_models.py again when the download "
              "works.")  # fmt: skip
    else:
        where = f"{source} does not have them intact" if source else f"there is no {BUNDLE_MODELS} folder"
        print(f"This is an offline build: the OCR models come only from the offline bundle, and {where}.")
        print("Scans are still read, by one OCR engine. Unzip the full offline bundle over this folder, then run this "
              f"again (developers online: {offline.INTERNET_ENV}=1 downloads them).")  # fmt: skip
    return 1


def table_finder(args: argparse.Namespace) -> bool:
    """The table finder's model: AP Coder reads it from the bundle's models/ folder (or the data folder's), so there
    is nothing to copy: it is reported, and downloaded only when asked (``--table-finder``, online: the launcher's
    setup from the code alone, or a developer with the opt-in), into the data folder's models/ folder (a models/
    folder in the code would make it look like an offline bundle). True when it is in place, intact."""
    name = offline.TABLE_FINDER_NAME
    if offline.table_finder_path() is not None:
        print(f"Table finder: {name} present.")
        return True
    online = args.table_finder and offline.internet_allowed() and not args.offline and not args.check
    if online:
        folder = offline.table_finder_dirs()[-1]
        result = fetch(folder, None, online=True, models=(offline.table_finder_file(),))
        if result.ok:
            print(f"Table finder: {name} downloaded into {folder}.")
            return True
    print(f"Table finder: {name} missing (it comes with the offline bundle's models folder): line items are read "
          "without it.")  # fmt: skip
    return False


if __name__ == "__main__":
    sys.exit(main())
