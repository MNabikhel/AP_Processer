import json
import os

import pytest

from ap_coder.ai.imaging import render_page_images
from ap_coder.core.config import Settings
from ap_coder.ops import cli
from tests.conftest import SAMPLES


def test_settings_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "coder-prod")
    monkeypatch.setenv("AZURE_OPENAI_MODEL_NAME", "gpt-4o-mini")
    monkeypatch.setenv("AZURE_OPENAI_TEMPERATURE", "none")
    monkeypatch.setenv("AZURE_OPENAI_SUPPORTS_VISION", "false")
    monkeypatch.setenv("AP_VISION", "true")
    monkeypatch.setenv("AP_REVIEW_THRESHOLD", "0.9")
    s = Settings.from_env(tmp_path / "missing.env")
    assert s.openai.deployment == "coder-prod"
    assert s.openai.model_name == "gpt-4o-mini"
    assert s.openai.temperature is None
    assert s.openai.supports_vision is False
    assert s.engine.vision is True
    assert s.engine.review_threshold == 0.9

    s2 = s.with_overrides(di_model="prebuilt-invoice", deployment="other", vision=False)
    assert s2.document_intelligence.model_id == "prebuilt-invoice"
    assert s2.openai.deployment == "other"
    assert s2.engine.vision is False


def test_cli_schema_command(capsys):
    assert cli.main(["--db", "missing.db", "schema"]) == 0
    schema = json.loads(capsys.readouterr().out)
    assert "taxes_applied" in schema["properties"]["line_items"]["items"]["properties"]


def test_cli_evaluate_command(capsys):
    gt = str(SAMPLES / "ground_truth")
    assert cli.main(["evaluate", "--predictions", gt, "--ground-truth", gt]) == 0
    assert json.loads(capsys.readouterr().out)["meets_target"] is True


def test_watch_works_offline_without_azure_or_a_model(tmp_path, monkeypatch):
    """The folder watcher reads invoices on this computer like the dashboard does: no Azure and no local model is
    the offline pilot set-up, not "not set up yet"."""
    import os
    import shutil

    from ap_coder.core.store import Store, load_sample_setup

    for key in [k for k in os.environ if k.startswith(("AZURE_", "AP_LLM_"))]:
        monkeypatch.delenv(key)
    folder = tmp_path / "invoices"
    folder.mkdir()
    pdf = shutil.copy(SAMPLES / "northwind_ON_HST_NW-2026-0912.pdf", folder)
    os.utime(pdf, (1_700_000_000, 1_700_000_000))  # copied in long ago: settled
    db = tmp_path / "ap.db"
    env = tmp_path / "none.env"
    load_sample_setup(Store(db))  # the GL accounts imported: watch reads only then (B-1212)
    assert cli.main(["--env-file", str(env), "--db", str(db), "watch", str(folder), "--once", "--cache-dir", ""]) == 0
    assert [i["status"] for i in Store(db).list_invoices()] == ["review"]


def test_render_sample_pdf_pages():
    pdf = SAMPLES / "northwind_ON_HST_NW-2026-0912.pdf"
    images = render_page_images(pdf, max_pages=1)
    assert len(images) == 1 and images[0].data.startswith(b"\x89PNG")


def _cli(tmp_path, *args):
    return cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "a.db"), *args])


def test_cli_mistakes_are_one_line_and_a_non_zero_exit(tmp_path, monkeypatch, capsys):
    """A typo, nothing processed yet, no Azure: one plain line each, never a traceback."""
    for key in [k for k in os.environ if k.startswith("AZURE_")]:
        monkeypatch.delenv(key)
    assert _cli(tmp_path, "process", str(tmp_path / "typo")) == 2
    assert "Not found:" in capsys.readouterr().err
    assert _cli(tmp_path, "share-report", "--predictions", str(tmp_path / "out"), "-o", str(tmp_path / "r.md")) == 1
    assert "No report written: No processed invoices" in capsys.readouterr().err
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert _cli(tmp_path, "extract", str(pdf), "-o", str(tmp_path / "x"), "--cache-dir", "") == 1
    assert "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT is not set" in capsys.readouterr().err
    assert _cli(tmp_path, "extract", str(tmp_path / "typo.pdf"), "-o", str(tmp_path / "x")) == 2


def test_a_command_that_could_not_read_something_does_not_exit_0(tmp_path, monkeypatch, capsys):
    """An email that could not be read, or a page read that failed, is said on screen: the exit code says it too, so
    Task Scheduler or a script sees it."""
    from types import SimpleNamespace

    from ap_coder.ai import page_worker

    for key in [k for k in os.environ if k.startswith("AZURE_")]:
        monkeypatch.delenv(key)
    (tmp_path / "bad.msg").write_bytes(b"not an outlook email" * 40)
    good = tmp_path / "good.pdf"
    good.write_bytes(b"%PDF-1.4 good")

    class Pipeline:
        def __init__(self, *args, **kwargs):
            pass

        def process_many(self, inputs, workers=1, on_result=None):
            return [SimpleNamespace(ok=True, summary=lambda p=p: {"status": "", "file": p.name}) for p in inputs]

    monkeypatch.setattr(cli, "InvoicePipeline", Pipeline)
    out = ["-o", str(tmp_path / "out"), "--cache-dir", ""]
    assert _cli(tmp_path, "process", str(tmp_path / "bad.msg"), str(good), "--no-db", *out) == 1
    assert "could not be read" in capsys.readouterr().err
    (tmp_path / "bad2.msg").write_bytes(b"not an outlook email" * 40)
    assert _cli(tmp_path, "extract", str(tmp_path / "bad2.msg"), *out) == 2  # nothing left to extract

    monkeypatch.setattr(page_worker, "self_test_if_due", lambda *a, **k: None)
    monkeypatch.setattr(page_worker, "ready", lambda *a, **k: ("ovis", ""))
    monkeypatch.setattr(page_worker, "run_queue", lambda *a, **k: [page_worker.ReadOutcome(1, "failed")])
    assert _cli(tmp_path, "read-pages", "--cache-dir", "") == 1


def test_watch_uses_the_dashboard_invoices_folder(tmp_path, monkeypatch):
    """With AP_DB_PATH (or --db) the dashboard picks up files from the invoices folder next to the database: so
    does ``watch``, as its help says."""
    seen = []
    monkeypatch.setattr(cli, "watch_once", lambda args, settings, store, folder: seen.append(folder) or (0, 0))
    monkeypatch.setenv("AP_DB_PATH", str(tmp_path / "srv" / "ap_coder.db"))
    assert cli.main(["--env-file", str(tmp_path / "none.env"), "watch", "--once"]) == 0
    assert cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "b" / "x.db"), "watch",
                     "--once"]) == 0  # fmt: skip
    assert seen == [tmp_path / "srv" / "invoices", tmp_path / "b" / "invoices"]


def test_watch_and_read_pages_say_in_the_data_folder_that_they_run(tmp_path, monkeypatch):
    """B-167: an update stopped the older version's server but not its ``watch`` (nor ``read-pages``): each now
    leaves a note in the data folder while it runs (pid, folder, version), so the launcher finds and stops it."""
    import ap_coder
    from ap_coder.ai import page_worker
    from ap_coder.core import paths

    data = paths.private_dir()
    seen = []

    def note(command):
        found = [json.loads(p.read_text(encoding="utf-8")) for p in data.glob(".ap_coder_worker-*.json")]
        seen.append(found)
        assert found == [{"pid": os.getpid(), "command": command, "folder": str(paths.PROJECT_DIR),
                          "version": ap_coder.__version__, "build": paths.build_stamp(paths.PROJECT_DIR)["commit"],
                          "started": found[0]["started"]}]  # fmt: skip

    monkeypatch.setattr(cli, "watch_once", lambda *args: note("watch") or (0, 0))
    assert cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "a.db"), "watch", "--once"]) == 0
    monkeypatch.setattr(page_worker, "self_test_if_due", lambda *a, **k: note("read-pages"))
    monkeypatch.setattr(page_worker, "ready", lambda *a, **k: ("", "no model"))
    assert _cli(tmp_path, "read-pages", "--cache-dir", "") == 1
    assert len(seen) == 2 and list(data.glob(".ap_coder_worker-*")) == []  # removed when each stopped


def test_a_build_that_cannot_be_told_never_stops_watch_from_running(tmp_path, monkeypatch):
    """B-3853: the worker's note says its build since B-3825, worked out as it starts; in a checkout whose git answered
    in words Windows' code page can't read (git refusing a folder owned by another account, its path holding an "Á",
    for a scheduled task run as that account), working it out raised, and ``watch`` / ``read-pages`` no longer
    started at all. A build that can't be told is left unsaid ("") and the command runs, as a note that can't be
    written never stops it."""
    from ap_coder.core import paths

    def cannot(folder):
        raise UnicodeDecodeError("charmap", b"\x81", 0, 1, "character maps to <undefined>")

    data = paths.private_dir()
    seen = []
    monkeypatch.setattr(cli, "build_stamp", cannot)

    def check(*args):
        seen.extend(json.loads(p.read_text(encoding="utf-8"))["build"] for p in data.glob(".ap_coder_worker-*.json"))
        return 0, 0

    monkeypatch.setattr(cli, "watch_once", check)
    assert cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "a.db"), "watch", "--once"]) == 0
    assert seen == [""] and list(data.glob(".ap_coder_worker-*")) == []


def test_cli_labels_with_nothing_processed_writes_nothing(tmp_path, capsys):
    dest = tmp_path / "labels.xlsx"
    args = ["labels", "--predictions", str(tmp_path / "out"), "-o", str(dest)]
    assert _cli(tmp_path, *args) == 1 and not dest.exists()  # so the next run (after `process`) is not refused
    assert "Nothing to label" in capsys.readouterr().err


# --- Doctor: the checks an offline install needs ---------------------------------------------------------------


def test_doctor_python_range_matches_the_launcher():
    from ap_coder.ops.doctor import FAIL, PASS, _python_check

    assert _python_check((3, 12, 1))[1] == PASS and _python_check((3, 11, 0))[1] == PASS
    assert _python_check((3, 13, 2))[1] == PASS
    # No upper bound, like the launchers: a Mac with only Python 3.14 (or newer) is fine.
    assert _python_check((3, 14, 5))[1] == PASS and _python_check((3, 15, 0))[1] == PASS
    assert _python_check((3, 10, 4))[1] == FAIL  # requires-python is 3.11 (CI tests 3.11 to 3.14)
    assert _python_check((3, 9, 7))[1] == FAIL


def test_doctor_missing_packages_fail_with_the_offline_fix(reference, monkeypatch):
    """pymupdf reads every PDF, so it is a failure; the fix never needs the internet (pip install -e .)."""
    from ap_coder.core.config import LocalLLMSettings
    from ap_coder.ops import doctor

    gone = {"pymupdf", "fastapi", "uvicorn", "pandas", "python-dotenv"}
    real = doctor._version
    monkeypatch.setattr(doctor, "_version", lambda pkg: None if pkg in gone else real(pkg))
    checks = {c.area: c for c in doctor.run_checks(Settings(llm=LocalLLMSettings(provider="off")), lambda: reference)}
    for pkg in gone:
        check = checks[f"package {pkg}"]
        assert check.status == doctor.FAIL and "APProcessor.bat" in check.detail
        assert "pip install" not in check.detail
    assert "PDFs can't be read" in checks["package pymupdf"].detail


def test_doctor_fails_without_pillow(reference, monkeypatch):
    """Pillow turns every photo or scanned image into a PDF to read: not only for --vision."""
    from ap_coder.core.config import LocalLLMSettings
    from ap_coder.ops import doctor

    real = doctor._version
    monkeypatch.setattr(doctor, "_version", lambda pkg: None if pkg == "pillow" else real(pkg))
    checks = doctor.run_checks(Settings(llm=LocalLLMSettings(provider="off")), lambda: reference, llm_checks=False)
    (pillow,) = [c for c in checks if c.area == "package pillow"]
    assert pillow.status == doctor.FAIL and "images can't be read" in pillow.detail
    assert doctor.exit_code(checks) != 0


def test_doctor_skips_the_local_model_when_ai_coding_is_off(reference, monkeypatch):
    from ap_coder.core.config import LocalLLMSettings
    from ap_coder.ops import doctor

    def never(*args, **kwargs):
        raise AssertionError("asked the local server although AI coding is off")

    monkeypatch.setattr(doctor, "check_server", never)
    checks = {c.area: c for c in doctor.run_checks(Settings(llm=LocalLLMSettings(provider="off")), lambda: reference)}
    assert checks["local model"].status == doctor.SKIP and "turned off" in checks["local model"].detail


def test_commands_use_the_database_the_dashboard_uses(monkeypatch, tmp_path):
    """AP_DB_PATH picks the dashboard's database; read-pages and the other commands use the same one."""
    monkeypatch.setenv("AP_DB_PATH", str(tmp_path / "chosen.db"))
    assert cli.build_parser().parse_args(["read-pages"]).db == str(tmp_path / "chosen.db")
    monkeypatch.delenv("AP_DB_PATH")
    assert cli.build_parser().parse_args(["read-pages"]).db.endswith("ap_coder.db")


def test_a_commands_options_may_come_between_its_two_names_on_every_python():
    """B-3036: Python 3.11, 3.12.0 to 3.12.6 (Ubuntu 24.04's 3.12.3, a company server's) and 3.13.0 gave a command's
    second name, an optional one (backup's backup, journal's file), nothing once an option came between it and the
    first: ``backup restore --yes NAME`` stopped with "unrecognized arguments". Every order parses now; the forms the
    docs give, a command's own commands (users, hub), several files (process) and names after ``--`` as before."""

    def parse(*words):
        return vars(cli.build_parser().parse_args(list(words)))

    name, folder = "ap_coder-20261201-090000.db", r"\\fileserver\Backups\APCoder"
    for words in (
        ("restore", "--yes", name),
        ("restore", "--yes", "--from", folder, name),
        ("restore", "--from", folder, "--yes", name),
        ("restore", "--from", folder, name, "--yes"),
        ("restore", name, "--from", folder, "--yes"),  # the docs' order
        ("--yes", "restore", "--from", folder, name),
    ):
        args = parse("backup", *words)
        assert (args["action"], args["name"], args["yes"]) == ("restore", name, True), words
        assert args["source"] == (folder if "--from" in words else None), words
    assert parse("backup", "check", "--from", folder, name)["name"] == name
    assert parse("backup", "list", "--from", folder)["name"] is None
    for words in (("import", "--dry-run", "R09321.csv"), ("import", "--anyway", "--dry-run", "R09321.csv"),
                  ("import", "R09321.csv", "--dry-run"), ("--dry-run", "import", "R09321.csv")):  # fmt: skip
        args = parse("journal", *words)
        assert (args["action"], args["target"], args["dry_run"]) == ("import", "R09321.csv", True), words
    assert parse("journal", "forget", "all")["target"] == "all"

    assert parse("process", "a.pdf", "--workers", "2", "b.pdf", "-o", "out")["inputs"] == ["a.pdf", "b.pdf"]
    assert parse("process", "--", "-a.pdf", "b.pdf")["inputs"] == ["-a.pdf", "b.pdf"]
    assert parse("process", "-o", "out", "--", "-a.pdf")["inputs"] == ["-a.pdf"]
    assert parse("backup", "restore", "--", "-old.db")["name"] == "-old.db"
    args = parse("users", "add", "--admin", "pat", "--name", "Pat Lee")
    assert (args["users_command"], args["username"], args["admin"], args["name"]) == ("add", "pat", True, "Pat Lee")
    assert (parse("users", "role", "pat", "approver")["role"], parse("users", "sign-in", "off")["state"]) == (
        "approver", "off")  # fmt: skip
    assert parse("hub", "export", "--full", "--dry-run")["full"] is True
    assert parse("jde", "sync", "--only", "suppliers", "vouchers")["only"] == ["suppliers", "vouchers"]
    assert parse("watch", "--once", "invoices")["folder"] == "invoices"
    assert parse("server-update", "--dry-run", "bundle.zip")["bundle"] == "bundle.zip"
    for wrong in (("backup", "restore", name, "other.db"), ("backup", "restore", "--never", name), ("backup",),
                  ("journal", "load", "R09321.csv"), ("users", "add")):  # fmt: skip
        with pytest.raises(SystemExit):
            parse(*wrong)


@pytest.mark.parametrize("command", [("chart", "show"), ("doctor",), ("users", "roles"), ("schema",),
                                     ("backup", "list"), ("jde", "status")])  # fmt: skip
def test_a_command_whose_reader_has_gone_ends_with_no_traceback(tmp_path, command):
    """Read-only commands whose output went to a program that stops reading (``chart show | head -1``) ended in a
    BrokenPipeError traceback: B-3465 and B-3475 ended it for the loads and the backups' restore alone. The command
    line's entry now lets go of that one error for every command, with no traceback and exit code 1, as a dry run's
    (B-3581)."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(root), "AP_PRIVATE_DIR": str(tmp_path / "data"), "AP_ALLOW_INTERNET": "0",
           "AP_LLM_BASE_URL": "http://127.0.0.1:9/v1"}  # fmt: skip
    (tmp_path / "data").mkdir()
    (tmp_path / "empty.env").write_text("", encoding="utf-8")
    reader, writer = os.pipe()
    os.close(reader)  # (the reader gone before the first line)
    try:
        args = [sys.executable, "-m", "ap_coder", "--env-file", str(tmp_path / "empty.env"), *command]
        done = subprocess.run(args, cwd=root, env=env, stdout=writer, stderr=subprocess.PIPE, text=True, timeout=300)
    finally:
        os.close(writer)
    assert "Traceback" not in done.stderr and "Exception ignored" not in done.stderr, done.stderr
    assert done.returncode == 1, (done.returncode, done.stderr)


def test_a_broken_pipe_that_is_not_standard_outputs_is_still_raised(monkeypatch, capsys):
    """Only standard output's reader gone is let go of: a broken pipe of a socket or of another program a command
    talks to, with standard output still read, ends in its traceback as before (B-3581)."""
    from ap_coder.ops import console

    assert console.reader_gone(BrokenPipeError(32, "Broken pipe")) is False
    assert console.reader_gone(ValueError("not a write")) is False
    monkeypatch.setattr(cli, "cmd_schema", lambda args: (_ for _ in ()).throw(BrokenPipeError(32, "Broken pipe")))
    with pytest.raises(BrokenPipeError):
        cli.main(["schema"])
    capsys.readouterr()


@pytest.mark.parametrize("stderr_too", [False, True])
def test_a_command_with_no_standard_output_ends_with_its_own_exit_code(tmp_path, monkeypatch, stderr_too):
    """With no standard output at all (``sys.stdout`` None: pythonw.exe, a scheduled task or a service wrapper that
    gives the process no handles), a command did its work and then raised AttributeError from the command line's
    own flush: a backup made ended with a traceback and exit code 1. Each command ends with its own exit code again,
    standard error gone too or not; a backup that cannot be found still says 1 (B-3600)."""
    import sys

    from ap_coder.core.store import Store

    store = Store(tmp_path / "data" / "ap_coder.db")
    monkeypatch.setattr(sys, "stdout", None)
    if stderr_too:
        monkeypatch.setattr(sys, "stderr", None)
    db = ["--db", str(store.path)]
    assert cli.main(["schema"]) == 0
    assert cli.main([*db, "backup", "now"]) == 0
    assert len(store.list_backups()) == 1
    assert cli.main([*db, "backup", "list"]) == 0
    assert cli.main([*db, "backup", "check", "not-there.db"]) == 1
    assert cli.main(["--env-file", str(tmp_path / "none.env"), "schema"]) == 0  # (with "no settings file" said)


@pytest.mark.parametrize("argv", [["serve", "--port", "99999"], ["dashboard", "--port", "0"],
                                  ["serve", "--port", "-8"], ["service", "install", "--port", "70000"]])  # fmt: skip
def test_a_port_out_of_range_is_said_in_words(argv, capsys):
    """``serve --port 99999`` ended in Python's OverflowError with a traceback, from the socket it bound. Every
    command's port is now checked as it is read: from 1 to 65535, said in words, nothing started (B-3584)."""
    with pytest.raises(SystemExit) as stopped:
        cli.build_parser().parse_args(argv)  # (read alone: nothing is started, whatever is read)
    err = capsys.readouterr().err
    assert stopped.value.code == 2 and "The port must be from 1 to 65535" in err and "Traceback" not in err, err


def test_pilot_score_of_a_file_that_is_not_there_says_so_in_words(tmp_path, capsys):
    """``pilot-score --vouchers`` of a file that is not there printed Python's own error ("[Errno 2] No such file or
    directory"); it now says it as ``chart import`` and ``journal import`` do (B-3584)."""
    db = str(tmp_path / "ap.db")
    for argv in (["--vouchers", str(tmp_path / "no-such-vouchers.xlsx")],
                 ["--vouchers", str(tmp_path / "no-such-headers.csv"), "--proposed", "--journal",
                  str(tmp_path / "no-such-journal.csv")],
                 ["--journal", str(tmp_path / "no-such-journal.csv")]):  # fmt: skip
        assert cli.main(["--db", db, "pilot-score", *argv]) == 1
        err = capsys.readouterr().err
        assert f"There is no file {tmp_path / 'no-such-'}" in err and "Errno" not in err, err


def test_a_settings_file_named_that_is_not_there_is_said_and_serve_does_not_start(tmp_path, monkeypatch, capsys):
    """``--env-file`` naming a file that is not there was ignored without a word: the command ran on the defaults.
    It is now said once; and ``serve`` stops there, since on the defaults it could open another data folder than
    the one the settings file names (B-3584)."""
    missing = tmp_path / "no-such.env"
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "data"))
    started = []
    monkeypatch.setattr(cli, "cmd_serve", lambda args: started.append(args) or 0)
    for command in ("serve", "dashboard"):
        assert cli.main(["--env-file", str(missing), command, "--no-browser"]) == 2
        err = capsys.readouterr().err
        assert err.count(str(missing)) == 1 and "not started" in err, err
    assert started == []
    cli.main(["--env-file", str(missing), "--db", str(tmp_path / "ap.db"), "schema"])
    err = capsys.readouterr().err
    assert err.count(str(missing)) == 1 and "defaults" in err, err
    (tmp_path / "there.env").write_text("", encoding="utf-8")
    cli.main(["--env-file", str(tmp_path / "there.env"), "--db", str(tmp_path / "ap.db"), "schema"])
    assert "there.env" not in capsys.readouterr().err


def test_read_pages_says_why_nothing_was_read_with_one_full_stop(tmp_path, monkeypatch, capsys):
    """``read-pages`` added a full stop to a reason that already ended with one ("...Start server).."), B-3584."""
    from ap_coder.ai import page_reader

    note = "Nothing answered at the page reader's address: start LM Studio's server (Developer tab → Start server)."
    down = page_reader.ReaderStatus(reachable=False, lm_studio=False, model="", document_reader=False, state="down",
                                    candidates=[], note=note)  # fmt: skip
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: down)
    (tmp_path / "e.env").write_text("", encoding="utf-8")
    code = cli.main(["--env-file", str(tmp_path / "e.env"), "--db", str(tmp_path / "ap.db"), "read-pages",
                     "--cache-dir", ""])  # fmt: skip
    err = capsys.readouterr().err
    assert code == 1 and f"Nothing read: {note}\n" in err and ".." not in err, err


def test_the_example_settings_say_the_azure_reader_is_used_on_an_admins_switch_without_internet_allowed():
    """.env.example put Azure Document Intelligence's endpoint and key under "IGNORED by the offline build. Used
    only when AP_ALLOW_INTERNET=1", while since D-245 they are used once an Admin switches it on in Settings →
    Reading, without AP_ALLOW_INTERNET (ai/azure_check.py). The comment above each says so; the other cloud settings
    stay a developer's (B-3585)."""
    from ap_coder.ai import azure_check
    from tests.conftest import ROOT

    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    for name in (azure_check.ENDPOINT_ENV, azure_check.KEY_ENV):
        at = next(i for i, line in enumerate(lines) if line.startswith(f"# {name}="))
        block = " ".join(" ".join(lines[max(i for i in range(at) if lines[i].startswith("# ---")) : at]).split(" # "))
        assert "Settings → Reading" in block and "IGNORED" not in block, block
        assert "AP_ALLOW_INTERNET is neither needed nor changed" in block, block
    developer = "\n".join(lines[next(i for i, line in enumerate(lines) if "Developer only" in line) :])
    assert "IGNORED by the offline build" in developer and "# AZURE_OPENAI_ENDPOINT=" in developer


def _settings_read() -> dict[str, str]:
    """Every AP_ / AZURE_ setting the code reads from the environment (the .env), with a module reading it: the first
    argument of ``_env``, ``_env_bool``, ``_env_float``, ``_env_int``, ``env_path``, ``os.getenv`` and
    ``os.environ.get`` / ``[...]``, written out or a module's constant."""
    import ast
    import re

    from tests.conftest import ROOT

    readers = {"_env", "_env_bool", "_env_float", "_env_int", "env_path", "getenv"}
    found: dict[str, str] = {}
    for path in sorted((ROOT / "ap_coder").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = {target.id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
                     and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                     for target in node.targets if isinstance(target, ast.Name)}  # fmt: skip

        def name_of(node, constants=constants):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            return constants.get(node.id, "") if isinstance(node, ast.Name) else ""

        for node in ast.walk(tree):
            given = ""
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                on_environ = isinstance(func, ast.Attribute) and ast.unparse(func.value).endswith("environ")
                if called in readers or called == "get" and on_environ:
                    given = name_of(node.args[0])
            elif isinstance(node, ast.Subscript) and ast.unparse(node.value).endswith("environ"):
                given = name_of(node.slice)
            if re.fullmatch(r"(AP|AZURE)_[A-Z0-9_]+", given):
                found.setdefault(given, str(path.relative_to(ROOT)))
    return found


def test_every_setting_the_code_reads_from_the_env_is_named_in_a_guide():
    """Settings the code read from the .env that no guide and no .env.example named (AP_PAGE_READER_MODEL and
    AP_DEVELOPER_TOOLS among them, which messages on screen tell a person to set or remove) could not be looked up.
    Each is named in a guide (docs/REFERENCE.md lists the developers' and the benchmark's), so the next one added
    cannot be missed (B-3586)."""
    import re

    from tests.conftest import ROOT

    guides = [ROOT / "README.md", ROOT / ".env.example"]
    guides += [p for p in sorted((ROOT / "docs").glob("*.md")) if p.name not in ("BUGS.md", "decisions.md")]
    text = "\n".join(p.read_text(encoding="utf-8") for p in guides)
    read = _settings_read()
    assert {"AP_LLM_BASE_URL", "AP_PAGE_READER_MODEL", "AP_DEVELOPER_TOOLS", "AZURE_OPENAI_SEED"} <= set(read), read
    assert {name: where for name, where in read.items() if not re.search(rf"\b{name}\b", text)} == {}
