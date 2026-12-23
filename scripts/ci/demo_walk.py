"""The live demo given on this computer as ``docs/DEMO_RUN_SHEET.md`` says it, in a real browser (CI's job "the demo
on Windows"; D-444). From any Python with Playwright, its Chromium and openpyxl, not AP Coder's own:

    python scripts\\ci\\demo_walk.py --app FOLDER --work FOLDER [--port 8501]

``--app`` is an AP Coder folder as a presenter has it, not set up yet; ``--work`` gets an empty user folder (its name
has a space and an accent), the pictures (``pictures``), the workbooks and AP Coder's windows as text.

1. What goes wrong for real people first (D-446), each to end in a plain message: ``scripts/demo.bat``
   (``demo.command`` elsewhere) alone, as Windows unpacks it from an opened ZIP; no internet; on Windows, a folder whose
   path is too long; then a setup whose window is closed halfway.
2. Started again on that half-made setup: it finishes it, with the internet, and must open the browser on the demo (a
   stand-in for the browser writes the address down). Closed.
3. The day itself: started again with every proxy and package index pointing at a closed port. The run sheet's steps
   are clicked in Chromium, the exported workbook is opened, "Start the demo again" is pressed, and all of it is done
   once more. A second double-click only opens the browser on it again.
4. Started with its port taken by another program: it opens on the next one, and says so. Then with the presenter's
   own AP Coder, on its very first start, open from the same folder: it says at once to close that one.

A step that does not show what the run sheet says ends the run (exit 1), with a picture of the page and what AP
Coder's window said. The browser may ask nothing but this computer.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.browser import Counted, settle  # noqa: E402 - (after the path: run from a checkout)

WINDOWS = os.name == "nt"
SETUP_WAIT, START_WAIT, READ_WAIT = 900.0, 180.0, 120.0  # seconds: the first start, a later one, the invoices read
PORT = 8501  # AP Coder's own
CLOSED = "http://127.0.0.1:9"  # nothing listens there: what asks the internet through it gets no answer
SUMMARY = {"2310": 247.9, "6000": 3192.88, "6010": 2112.18}  # "By GL account" of the two invoices approved
LONG = 150  # characters: a folder whose packages pass Windows' 260 (the longest is 124 inside .venv)
INVOICES = [("PO-77120", 3053.12), ("PO-77311", 2499.84)]


UNSAID = ("LM Studio", "OvisOCR2", "GL accounts", "JD Edwards", "Traceback")  # in the demo's window (D-446)


class Failed(Exception):
    """A step did not go as the run sheet says: said in plain words."""


def check(ok: object, text: str) -> None:
    if not ok:
        raise Failed(text)


def child_env(user: Path, opened: Path) -> dict[str, str]:
    """The presenter's own: a user folder with nothing of AP Coder's in it, no AP Coder setting but the release
    question switched off. The "browser" writes the address it is given into ``opened``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AP_", "PYTHON")) and k != "BROWSER"}
    writes = opened.with_name("browser.py")
    writes.write_text("import sys\nopen(sys.argv[1], 'a', encoding='utf-8').write(sys.argv[2] + '\\n')\n", "utf-8")
    browser = " ".join(f'"{Path(p).as_posix()}"' for p in (sys.executable, writes, opened)) + " %s"
    env.update(HOME=str(user), USERPROFILE=str(user), BROWSER=browser, AP_UPDATE_CHECK="0")
    if not WINDOWS:
        env.setdefault("DISPLAY", ":0")  # (AP Coder opens a browser only where there is a desktop)
    return env


def cut_off(env: dict[str, str]) -> dict[str, str]:
    """``env`` with the internet cut off, as CI's offline jobs do it."""
    lowered = {"http_proxy", "https_proxy", "all_proxy", "no_proxy", "pip_index_url"}
    return {k: v for k, v in env.items() if k.lower() not in lowered} | {
        "HTTP_PROXY": CLOSED, "HTTPS_PROXY": CLOSED, "ALL_PROXY": CLOSED, "NO_PROXY": "127.0.0.1,localhost",
        "PIP_INDEX_URL": f"{CLOSED}/simple"}  # fmt: skip


def asked(url: str, token: str = "") -> bytes:
    """What AP Coder answers, asked directly (never through a proxy); b"" while it does not answer."""
    request = urllib.request.Request(url, data=b"" if token else None,
                                     headers={"X-Requested-With": "ap-coder", "X-AP-Coder-Token": token})  # fmt: skip
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as answer:
            return answer.read()
    except OSError:
        return b""


def launcher(app: Path) -> list[str]:
    return ["cmd", "/c", str(app / "scripts" / "demo.bat")] if WINDOWS else [str(app / "scripts" / "demo.command")]


def end(window: subprocess.Popen) -> None:
    """The window closed with its X: it and everything it started end at once."""
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(window.pid), "/T", "/F"], capture_output=True)
    else:
        with contextlib.suppress(ProcessLookupError):  # (it ended by itself)
            os.killpg(window.pid, signal.SIGTERM)
    window.wait(30)


def window_said(log: Path) -> str:
    return log.read_text(encoding="utf-8", errors="replace")


def stops(app: Path, env: dict[str, str], log: Path, wait: float, *words: str) -> None:
    """A start that can't go on: it ends by itself, with ``words`` in its window."""
    began = time.monotonic()
    with log.open("w", encoding="utf-8") as out:
        done = subprocess.run(launcher(app), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                              timeout=wait)  # fmt: skip
    said = window_said(log)
    missing = [w for w in (*words, "What to do:") if w not in said]
    print(f"--- {log.stem}: ended with {done.returncode} after {time.monotonic() - began:.0f} s\n{said}", flush=True)
    check(done.returncode == 1 and not missing, f"{log.name}: ended with {done.returncode}, not saying {missing}")
    check(not any(w in said for w in UNSAID), f"{log.name} says one of {UNSAID}")


def troubles(app: Path, env: dict[str, str], work: Path) -> None:
    """A presenter's first tries that can't work, and a setup cut short: the next start must carry on from it."""
    name = "demo.bat" if WINDOWS else "demo.command"
    alone = work / "Temp1_demo.zip" / app.name
    (alone / "scripts").mkdir(parents=True)
    shutil.copy2(app / "scripts" / name, alone / "scripts")
    stops(alone, env, work / "window-in-the-zip.txt", 60, "The demo can't find AP Coder's files")
    stops(app, cut_off(env), work / "window-no-internet.txt", 120, "can't reach the package site",
          "Nothing was installed", f"{name} again")  # fmt: skip
    check(not (app / ".venv").exists(), "a start with no internet left a .venv")
    if WINDOWS:  # (the job switches Windows' long paths off, as they are on a new laptop)
        deep = work / "long"
        deep /= "x" * (LONG - len(str(deep)) - 1)
        shutil.copytree(app, deep)
        stops(deep, env, work / "window-long-path.txt", SETUP_WAIT, "path is too long for Windows", f"{name} in it")
        shutil.rmtree(rf"\\?\{deep}", ignore_errors=True)
    print("--- a setup whose window is closed halfway", flush=True)
    with (work / "window-cut-short.txt").open("w", encoding="utf-8") as out:
        window = subprocess.Popen(launcher(app), env=env, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, start_new_session=not WINDOWS)  # fmt: skip
    began = time.monotonic()
    try:
        while len(list((app / ".venv").rglob("*.dist-info"))) < 8:  # pip has started unpacking the packages
            check(window.poll() is None, "the setup ended before it was closed")
            check(time.monotonic() - began < SETUP_WAIT, "the setup never got to its packages")
            time.sleep(0.2)
    finally:
        end(window)
    print(f"    closed after {time.monotonic() - began:.0f} s", flush=True)


@contextlib.contextmanager
def started(app: Path, user: Path, env: dict[str, str], log: Path, opened: Path, wait: float, port: int | None,
            at: int = PORT):  # fmt: skip
    """``scripts/demo.bat`` in a window of its own until it has opened the browser: the address it opened; closed
    after, as closing the window does, and everything it started ended. ``at``: the port it must choose by itself."""
    opened.unlink(missing_ok=True)
    line = launcher(app) + (["--port", str(port)] if port else [])
    began = time.monotonic()
    with log.open("w", encoding="utf-8") as out:
        window = subprocess.Popen(line, cwd=app / "scripts", env=env, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, start_new_session=not WINDOWS)  # fmt: skip
    try:
        while not (opened.is_file() and opened.read_text(encoding="utf-8").strip()):
            check(window.poll() is None, f"the window ended ({window.returncode}) before it opened the browser")
            check(time.monotonic() - began < wait, f"no browser was opened within {wait:.0f} s")
            time.sleep(0.5)
        address = opened.read_text(encoding="utf-8").split()[0]
        check(re.fullmatch(rf"http://127\.0\.0\.1:{port or at}/?", address), f"the browser was sent to {address}")
        check(b"ap-coder" in asked(f"{address.rstrip('/')}/healthz"), f"{address} did not answer as it was opened")
        print(f"    the browser was opened on {address} after {time.monotonic() - began:.0f} s", flush=True)
        found = [w for w in UNSAID if w in window_said(log)]
        check(not found, f"the demo's window says {found}")
        yield address.rstrip("/")
        record = json.loads((user / "APCoder-demo" / ".ap_coder_server.json").read_text(encoding="utf-8"))
        asked(f"{address.rstrip('/')}/shutdown", str(record["token"]))
        check(window.wait(60) == 0, f"the window ended with {window.returncode}, not 0")
    finally:
        if window.poll() is None:
            end(window)


def second_double_click(app: Path, env: dict[str, str], log: Path, opened: Path, base: str) -> None:
    """The demo double-clicked again while it is open: the browser is sent to it, and nothing else is started."""
    with log.open("w", encoding="utf-8") as out:
        done = subprocess.run(launcher(app), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                              timeout=START_WAIT)  # fmt: skip
    check(done.returncode == 0 and "already running" in window_said(log), f"a second double-click: {window_said(log)}")
    sent = opened.read_text(encoding="utf-8").split()
    check([a.rstrip("/") for a in sent] == [base, base], f"after a second double-click the browser was sent to {sent}")
    print("    double-clicked again: the browser is sent to the same page", flush=True)


def own_open_first(app: Path, env: dict[str, str], work: Path) -> None:
    """The presenter's own AP Coder, on its very first start, open from the same folder: the demo says at once to close
    it (B-4324, B-4325), and leaves it running."""
    own = app / ("APProcessor.bat" if WINDOWS else "APProcessor.command")
    log = work / "window-own.txt"
    with log.open("w", encoding="utf-8") as out:
        window = subprocess.Popen(["cmd", "/c", str(own)] if WINDOWS else [str(own)], env=env,
                                  stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                  start_new_session=not WINDOWS)  # fmt: skip
    began = time.monotonic()
    try:
        while not (found := re.search(r"AP Coder is running at (http://127\.0\.0\.1:\d+)", window_said(log))):
            check(window.poll() is None, f"their own AP Coder ended before it opened: {window_said(log)}")
            check(time.monotonic() - began < START_WAIT, f"their own AP Coder did not open: {window_said(log)}")
            time.sleep(0.5)
        stops(app, env, work / "window-own-open.txt", 120, "already open from this folder on another data folder")
        check(b"ap-coder" in asked(f"{found[1]}/healthz"), "the demo stopped their own AP Coder")
        check(window.poll() is None, "their own AP Coder's window ended")
    finally:
        if window.poll() is None:
            end(window)


class Demo:
    """The run sheet's steps on one page, each timed, with a picture of what it shows."""

    def __init__(self, page: Any, base: str, work: Path) -> None:
        self.page, self.base, self.work, self.round, self.taken = page, base, work, 0, 0
        (work / "pictures").mkdir(exist_ok=True)

    def picture(self, name: str) -> None:
        self.taken += 1
        self.page.screenshot(path=self.work / "pictures" / f"{self.taken:02}-{name}.png")

    def shows(self, *words: str) -> None:
        said = " ".join(self.page.inner_text("body").split())
        missing = [w for w in words if w not in said]
        check(not missing, f"{self.page.url} does not say {missing}; it says: {said[:1500]}")

    def press(self, name: str, within: str = "main") -> None:
        """The button or link of these words, as a person finds it."""
        found = self.page.locator(within).locator("a, button").filter(has_text=name).filter(visible=True)
        check(found.count(), f"{self.page.url} has no “{name}” to click")
        found.first.click()

    def menu(self, name: str) -> None:
        self.page.locator(f'.nav-link[title="{name}"]').click()
        settle(self.page)

    def add(self, button: str) -> None:
        """``button`` pressed on Add invoices, then the way to the queue it offers once they are read."""
        self.press(button)
        # (the list beside it, "Recently processed", offers the same link before they are read)
        link = self.page.locator("#job-actions a").filter(has_text="Go to the review queue")
        link.wait_for(timeout=READ_WAIT * 1000)
        settle(self.page)
        self.picture("added")
        link.click()
        settle(self.page)

    def open(self, number: str) -> None:
        self.page.locator(".rq-list a.rq-row").filter(has_text=number).click()
        self.page.wait_for_url(re.compile(r"/review/\d+"))
        settle(self.page)
        self.shows(number, "All adds up")

    def approve(self) -> None:
        here = self.page.url
        self.press("Approve & teach", "body")
        self.page.wait_for_url(lambda url: url != here)
        settle(self.page)

    def codes(self) -> list[str]:
        return [box.input_value() for box in self.page.locator('[form="inv"][name="line_gl"]').all()]

    def give(self) -> None:
        """Steps 1 to 7."""
        self.round += 1
        began = time.monotonic()
        self.shows("Add the sample invoices")
        self.picture("start")
        self.add("Add the sample invoices")
        self.shows("Ready · 6", "Needs attention · 2")
        self.picture("queue")
        self.open("PO-77120")
        check(self.codes() == ["6000", "UNASSIGNED", "6000"], f"PO-77120's accounts: {self.codes()}")
        self.picture("to-correct")
        self.press("Line 2: no GL account yet", "body")
        self.page.keyboard.type("6010", delay=60)
        self.page.keyboard.press("Enter")
        settle(self.page)
        check(self.codes() == ["6000", "6010", "6000"], f"PO-77120's accounts once corrected: {self.codes()}")
        self.picture("corrected")
        self.approve()
        self.menu("Add invoices")
        self.add("Add its next invoice")
        last = self.page.locator(".rq-list a.rq-row").last.inner_text()
        check("PO-77311" in last, f"the queue's last row is not PO-77311 but {last!r}")
        self.open("PO-77311")
        check(self.codes() == ["6000", "6000", "6010"], f"PO-77311's accounts: {self.codes()}")
        self.picture("learned")
        self.approve()
        self.menu("Exports")
        with self.page.expect_download() as download:
            self.press("Export 2 invoices")
        book = self.work / f"export-{self.round}-{download.value.suggested_filename}"
        download.value.save_as(book)
        settle(self.page)
        self.picture("exported")
        self.workbook(book)
        self.press("See the time saved")
        self.page.wait_for_url("**/time-saved")
        settle(self.page)
        self.picture("time-saved")
        self.time_saved()
        seconds = time.monotonic() - began
        print(f"    round {self.round}: steps 1 to 7 in {seconds:.0f} s, clicked with no pause", flush=True)

    def workbook(self, path: Path) -> None:
        import openpyxl

        book = openpyxl.load_workbook(path)
        heads, *rows = book["Invoices"].iter_rows(values_only=True)
        number, total = heads.index("Invoice #"), heads.index("Total")
        check(sorted((r[number], r[total]) for r in rows if r[number]) == INVOICES, f"{path.name}, Invoices: {rows}")
        summary = {r[0]: r[3] for r in book["By GL account"].iter_rows(min_row=2, values_only=True) if r[0]}
        check(summary == SUMMARY, f"{path.name}, By GL account: {summary}")
        book.close()
        print(f"    {path.name}: {path.stat().st_size:,} bytes, sheets {book.sheetnames}", flush=True)

    def time_saved(self) -> None:
        self.shows("2 invoices took", "by our estimate", "Nobody was timed keying by hand")
        for row in self.page.locator("main table tbody tr").all():
            said = " ".join(row.inner_text().split())
            read = re.search(r"read in ([\d.]+) s, on screen (?!0 s)", said)
            check(read and float(read[1]) > 0, f"an invoice with no measured time: {said}")
            print(f"    {said}", flush=True)

    def again(self) -> None:
        self.page.once("dialog", lambda question: question.accept())
        self.press("Start the demo again", "body")
        self.page.locator("main button").filter(has_text="Add the sample invoices").wait_for()
        settle(self.page)


def on_the_day(base: str, work: Path) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        path = os.environ.get("AP_CHROMIUM")  # (a Chromium already on this computer)
        browser = Counted(p.chromium.launch(executable_path=path, args=["--no-proxy-server"]))
        page = browser.new_page(viewport={"width": 1366, "height": 768}, locale="en-CA")  # a laptop's screen
        wrong: list[str] = []
        page.on("pageerror", lambda e: wrong.append(f"a script failed: {e}"))
        page.on("response", lambda r: wrong.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        page.on("request", lambda r: None if r.url.startswith((base, "data:", "blob:")) else wrong.append(r.url))
        demo = Demo(page, base, work)
        try:
            page.goto(base)
            settle(page)
            demo.give()
            demo.again()
            print("    “Start the demo again”: back at its beginning", flush=True)
            demo.give()
            demo.again()
            demo.picture("back-at-the-start")
            check(not wrong, f"the browser met: {wrong}")
        except BaseException:
            demo.picture("failed")
            print(f"    the browser was at {page.url}; it met: {wrong}", flush=True)
            raise
        finally:
            browser.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--app", type=Path, required=True, help="the AP Coder folder, as unzipped")
    p.add_argument("--work", type=Path, required=True, help="a new folder for the user folder, pictures and workbooks")
    p.add_argument("--port", type=int, help="another port than AP Coder's own")
    a = p.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    app, work = a.app.resolve(), a.work.resolve()
    user, opened = work / "Démo user", work / "opened.txt"
    user.mkdir(parents=True)
    env, log = child_env(user, opened), work / "window-1.txt"
    try:
        log.touch()
        troubles(app, env, work)
        print("--- the first start that is left alone: AP Coder sets itself up, with the internet", flush=True)
        with started(app, user, env, log, opened, SETUP_WAIT, a.port):
            said = window_said(log)
            check("First start on this computer" in said and "What to do: nothing. Leave this window open" in said,
                  "the first start's window does not say what happens and what to do")  # fmt: skip
        log = work / "window-2.txt"
        print("--- the day: started again with the internet cut off, the run sheet twice", flush=True)
        with started(app, user, cut_off(env), log, opened, START_WAIT, a.port) as base:
            on_the_day(base, work)
            if not a.port:
                second_double_click(app, cut_off(env), work / "window-second.txt", opened, base)
        if not a.port:
            print("--- started with its port taken by another program", flush=True)
            log = work / "window-port-taken.txt"
            with socket.create_server(("127.0.0.1", PORT)):
                with started(app, user, cut_off(env), log, opened, START_WAIT, None, at=PORT + 1):
                    check("in use by another program" in window_said(log), "the window does not say the port is taken")
            print("--- started while the presenter's own AP Coder is open from the same folder", flush=True)
            own_open_first(app, cut_off(env), work)
    except BaseException as exc:
        print(f"--- AP Coder's window ({log.name}):\n{log.read_text(encoding='utf-8', errors='replace')[-15000:]}")
        print(f"FAILED: {exc}")
        if isinstance(exc, Failed):
            return 1
        raise
    print("OK: the demo went as docs/DEMO_RUN_SHEET.md says, twice.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
