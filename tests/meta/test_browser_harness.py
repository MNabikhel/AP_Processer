"""The browser tests' own harness (tests/browser.py): what a test leaves open is closed, closing never hangs, and a test
waits for the page to have done with an action (``settle``)."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]

# A page that, as it leaves, sends what it has not saved with ``keepalive`` (invoice.js does, on ``pagehide``), and
# leaves on the answer of an action, as the review screen goes to the next invoice once an approval is answered.
LEAVING = textwrap.dedent("""
    import asyncio, sys, time
    sys.path.insert(0, sys.argv[2])
    from playwright.sync_api import sync_playwright
    from tests.browser import browser_on

    PAGE = (b"<html><body><script>addEventListener('pagehide', () => fetch('/check', {method: 'POST', "
            b"keepalive: true})); fetch('/approve', {method: 'POST'}).then((r) => r.json())"
            b".then((a) => location.assign(a.redirect));</script></body></html>")

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        body = PAGE if scope["path"] == "/" else b"next" if scope["path"] == "/next" else b'{"redirect": "/next"}'
        if scope["path"] in ("/approve", "/check"):
            await asyncio.sleep(0.2)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html")]})
        await send({"type": "http.response.body", "body": body})

    with sync_playwright() as p:
        chromium = p.chromium.launch(executable_path=sys.argv[1], args=["--no-proxy-server"])
        for i in range(10):
            with browser_on(chromium, app) as (browser, base):
                page = browser.new_page()
                page.goto(base + "/")
                time.sleep(0.2 + i * 0.004)  # the test ends as the page leaves: its keepalive request under way
            print("closed", i, flush=True)
        chromium.close()
""")


def test_in_a_browser_a_test_ending_as_its_page_leaves_is_closed_without_hanging(tmp_path):
    """B-2314: tests/web/test_account_picker.py hung for good about one run in six, after a test that ends on a
    Ctrl+Enter approval: the page goes to the next invoice as the test ends, and as it leaves it sends its unsaved
    edit with ``keepalive``; Chromium never answers the closing of a browser context (``Target.disposeBrowserContext``,
    also a page's close) asked while such a request is under way. ``browser_on`` waits until the test's server has
    been quiet a moment (at most a few seconds) before it closes the pages."""
    from tests.conftest import chromium_path

    path = chromium_path()
    if path is None:
        pytest.skip("Playwright with Chromium isn't installed")
    script = tmp_path / "leaving.py"
    script.write_text(LEAVING, encoding="utf-8")
    child = subprocess.Popen([sys.executable, str(script), path, str(ROOT)], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=os.name != "nt")  # fmt: skip
    try:
        said, _ = child.communicate(timeout=90)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            os.killpg(child.pid, signal.SIGKILL)  # (with its Playwright and Chromium)
        else:
            child.kill()
        said, _ = child.communicate()
        pytest.fail(f"closing a test's pages hung:\n{said}")
    assert child.returncode == 0 and said.count("closed") == 10, said


# A page whose button, as the review screen's edits do, marks the screen busy, asks the server 0.3 s later and draws
# its answer (0.4 s after that) before it says it is done.
LATER = (b"<html><body><button>Go</button><p id=out>before</p><script>"
         b"document.querySelector('button').onclick = () => { document.body.setAttribute('aria-busy', 'true');"
         b"setTimeout(() => fetch('/answer').then((r) => r.text()).then((t) => { out.textContent = t;"
         b"document.body.removeAttribute('aria-busy'); }), 300); };</script></body></html>")  # fmt: skip


async def _later(scope, receive, send):
    import asyncio

    if scope["type"] != "http":
        return
    if scope["path"] == "/answer":
        await asyncio.sleep(0.4)
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html")]})
    await send({"type": "http.response.body", "body": LATER if scope["path"] == "/" else b"after"})


def test_in_a_browser_settle_waits_for_what_an_action_started_where_networkidle_returns_at_once(chromium):
    """B-2851: the browser tests waited for "networkidle" after an action, to let the review screen check it and draw
    the answer; but Playwright's networkidle comes once a page, so asked for again it returns at once, whatever is
    under way. ``settle`` waits for the page's own word (aria-busy) and its requests."""
    from tests.browser import browser_on, settle

    with browser_on(chromium, _later) as (browser, base):
        page = browser.new_page()
        page.goto(base + "/")
        page.wait_for_load_state("networkidle")
        page.click("button")
        page.wait_for_load_state("networkidle")
        assert page.inner_text("#out") == "before"  # networkidle came as the page opened: no wait at all
        settle(page)
        assert page.inner_text("#out") == "after"
        page.click("button")
        settle(page)  # again: the request it sends counted too
        assert page.inner_text("#out") == "after" and page.get_attribute("body", "aria-busy") is None


# A page with a request under way when it is left (#go), as its address alone changes (#same) or as it downloads a file
# (#file); it writes each answer it gets.
LEFT = (b"<html><body><p id=out></p><button id=go>Go</button><button id=same>Same</button>"
        b"<a id=file href=/file>File</a><script>"
        b"const ask = () => fetch('/slow').then((r) => r.text()).then((t) => (out.textContent += t));"
        b"const on = (id, f) => (document.getElementById(id).onclick = f);"
        b"on('go', () => { fetch('/slow', {method: 'POST'}); ask();"
        b"setTimeout(() => location.assign('/next'), 100); });"
        b"on('same', () => { ask(); history.pushState(null, '', '/same'); });"
        b"on('file', () => { ask(); });</script></body></html>")  # fmt: skip


def test_in_a_browser_settle_never_waits_for_a_page_left_and_still_waits_for_the_one_shown(chromium):
    """B-4020: Chromium never says how a request ended whose page was left while it was under way, answered or not, so
    ``settle`` on the next page failed after 15 s with "icon.svg still under way" (or a check, or the vendor list),
    by chance on a busy computer. A request of the page shown counts as before, also once its address alone changed
    or a file was downloaded from it."""
    import asyncio
    import threading

    from tests.browser import browser_on, settle

    answered = threading.Event()  # /slow is answered once the test says so

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        path, headers = scope["path"], [(b"content-type", b"text/html")]
        while path == "/slow" and not answered.is_set():
            await asyncio.sleep(0.01)
        if path == "/file":
            headers.append((b"content-disposition", b"attachment; filename=a.txt"))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": {"/slow": b"after", "/file": b"file"}.get(path, LEFT)})

    def waits_for_the_answer(out: str) -> None:
        with pytest.raises(AssertionError, match="/slow'] still under way"):
            settle(page, wait=0.5)
        answered.set()
        settle(page)
        assert page.inner_text("#out") == out

    with browser_on(chromium, app) as (browser, base):
        page = browser.new_page()
        page.goto(base + "/")
        page.click("#go")
        page.wait_for_url("**/next")
        answered.set()
        settle(page)
        assert page.inner_text("#out") == ""  # the next page, which asked for nothing yet
        answered.clear()
        page.click("#same")
        assert page.url.endswith("/same")
        waits_for_the_answer("after")
        answered.clear()
        with page.expect_download():
            page.click("#file")
        page.evaluate("history.pushState(null, '', '/again')")
        waits_for_the_answer("afterafter")


def test_no_browser_test_waits_for_networkidle_after_its_page_opened():
    """B-2851: ``wait_for_load_state("networkidle")`` waits only for the page's opening; after an action it returns at
    once. A test waits with tests/browser.py's ``settle`` (or for what the page should show)."""
    found = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in sorted((ROOT / "tests").rglob("*.py"))
        if path.name not in ("browser.py", "test_browser_harness.py")
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"wait_for_load_state\(\s*[\"']networkidle", line)
    ]
    assert found == [], f"wait with tests/browser.py settle(page): {found}"


PLAYWRIGHT = "playwright"
# The fixture, its look-up and Playwright's own starts by their names, where no file of the tree says what they are.
BROWSER_NAMES = {"chromium", "chromium_path", "sync_playwright", "async_playwright"}


def _browser_tests_misnamed(tests: Path) -> list[str]:
    """The tests under ``tests`` that open a browser without ``in_a_browser`` in their names: a test, ``def`` or
    ``async def``, alone or in a class, that takes, marks (``usefixtures`` on it, its class or its module's
    ``pytestmark``) or asks by name (``getfixturevalue``) a fixture that opens one, or is in the reach of one that
    every test uses (``autouse``: its class's, its file's, a conftest.py's up), or calls a function that does. A
    name is found as pytest and Python find it (the test's class, its file and what its file imports, then each
    conftest.py from its folder up), and opens a browser when it imports or uses Playwright, under any name, or is
    built on a fixture or function that does, however far, a fixture's ``params`` asked by name included."""
    import ast
    import functools

    files = {path: ast.parse(path.read_text(encoding="utf-8")) for path in sorted(tests.rglob("*.py"))}

    def module(name: str, here: Path, level: int) -> Path | None:
        base = here.parents[level - 1] if level else tests.parent
        target = base.joinpath(*[part for part in name.split(".") if part])
        return next((p for p in (target.with_suffix(".py"), target / "__init__.py") if p in files), None)

    def bound(body: list[ast.stmt], here: Path) -> dict[str, Any]:
        """{name: its def, PLAYWRIGHT, a module of the tree (its file), or (the file it is imported from or named
        again in, its name there)} of one scope."""
        names: dict[str, Any] = {}
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names[node.name] = node
                names |= {
                    k.value.value: node
                    for d in getattr(node, "decorator_list", [])
                    if isinstance(d, ast.Call)
                    for k in d.keywords
                    if k.arg == "name" and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)
                }  # a fixture given its name: @pytest.fixture(name=...)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    first = a.name.split(".")[0]
                    found = PLAYWRIGHT if first == PLAYWRIGHT else module(a.name if a.asname else first, here, 0)
                    names[a.asname or first] = found
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and (node.module or "").split(".")[0] == PLAYWRIGHT:
                    names |= {a.asname or a.name: PLAYWRIGHT for a in node.names}
                else:  # a module of the tree, or a name in one
                    source = module(node.module or "", here, node.level)
                    for a in node.names:
                        found = module(f"{node.module or ''}.{a.name}", here, node.level)
                        names[a.asname or a.name] = found or ((source, a.name) if source else None)
            elif isinstance(node, ast.Assign):  # another name for one: "browser = screen.browser", "a, b = c, d"
                for target in node.targets:
                    both = isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
                    pairs = zip(target.elts, node.value.elts, strict=False) if both else [(target, node.value)]
                    names |= {t.id: (here, ast.unparse(v)) for t, v in pairs
                              if isinstance(t, ast.Name) and isinstance(v, (ast.Name, ast.Attribute))}  # fmt: skip
        return names

    scopes = {path: bound(tree.body, path) for path, tree in files.items()}
    up = {path: [path.parent, *path.parent.parents] for path in files}
    conftests = {path: [f / "conftest.py" for f in up[path] if f.is_relative_to(tests) and f / "conftest.py" in files]
                 for path in files}  # fmt: skip
    classes: dict[int, dict[str, Any]] = {}

    @functools.cache
    def find(name: str, here: Path, cls: ast.ClassDef | None = None, depth: int = 0) -> Any:
        """What ``name`` ("open", "helpers.open", "pw.sync_playwright") is in ``here`` (and ``cls``): (its file,
        its def, its class), PLAYWRIGHT, or None."""
        head, _, rest = name.partition(".")
        if cls is not None and id(cls) not in classes:
            classes[id(cls)] = bound(cls.body, here)
        if head == "self" and cls is not None:  # a method of the test's class
            head, _, rest = rest.partition(".")
        if isinstance(found := classes.get(id(cls), {}).get(head), ast.AST):
            return (here, found, cls) if not rest else None
        found = scopes[here].get(head)
        if depth > 20 or found == PLAYWRIGHT:
            return found if depth <= 20 else None
        if isinstance(found, Path):  # a module of the tree: what it holds under the rest of the name
            return find(rest, found, None, depth + 1) if rest else None
        if isinstance(found, tuple):
            return find(".".join(filter(None, [found[1], rest])), found[0], None, depth + 1)
        if found is not None:
            return (here, found, None) if not rest else None
        if here.name == "__init__.py" and (sub := module(head, here, 1)):  # a package's module
            return find(rest, sub, None, depth + 1) if rest else None
        conftest = next((c for c in conftests[here] if c != here and head in scopes[c]), None)
        return find(name, conftest, None, depth + 1) if conftest else None

    def marked(node: ast.AST) -> set[str]:
        """The fixtures named in ``usefixtures`` marks within ``node``."""
        return {arg.value for call in ast.walk(node) if isinstance(call, ast.Call)
                and getattr(call.func, "attr", "") == "usefixtures"
                for arg in call.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)}  # fmt: skip

    def autouse(body: list[ast.stmt]) -> list[ast.AST]:
        """The fixtures of ``body`` (a file's, a class's) that every test in their reach uses: ``autouse=True``."""
        return [n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and any(k.arg == "autouse" and isinstance(k.value, ast.Constant) and k.value.value is True
                        for d in n.decorator_list if isinstance(d, ast.Call) for k in d.keywords)]  # fmt: skip

    def pytestmark(body: list[ast.stmt]) -> set[str]:
        """The fixtures a ``pytestmark`` of ``body`` (a module's, a class's) marks for each of its tests."""
        marks = [
            n.value for n in body if isinstance(n, ast.Assign) and "pytestmark" in {ast.unparse(t) for t in n.targets}
        ]
        return {name for mark in marks for name in marked(mark)}

    def uses(node: ast.AST) -> set[str]:
        """The names ``node`` (a def or a class) takes, marks, asks for by name or uses; PLAYWRIGHT among them when
        it imports Playwright itself."""
        inner = [n for n in ast.walk(node) if n is not node]
        imported = [n for n in inner if isinstance(n, (ast.Import, ast.ImportFrom))]
        starts = {(getattr(n, "module", None) or "").split(".")[0] for n in imported if not getattr(n, "level", 0)}
        if PLAYWRIGHT in starts | {
            a.name.split(".")[0] for n in imported if isinstance(n, ast.Import) for a in n.names
        }:
            return {PLAYWRIGHT}
        named = {n.id for n in inner if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        chained = [n for n in inner if isinstance(n, ast.Attribute) and isinstance(n.value, (ast.Name, ast.Attribute))]
        named |= {ast.unparse(n) for n in chained}  # ("helpers.open", "pw.sync_playwright")
        asked = [c for c in inner if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "getfixturevalue"]
        named |= {a.value for c in asked for a in c.args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
        if asked:  # a fixture asking for its ``params`` by name
            named |= {p.value for d in getattr(node, "decorator_list", []) for k in getattr(d, "keywords", [])
                      if k.arg == "params" for p in ast.walk(k.value) if isinstance(p, ast.Constant)
                      and isinstance(p.value, str)}  # fmt: skip
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            named |= {a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)} - {"self"}
            named |= {m for d in node.decorator_list for m in marked(d)}
        return named

    opening: dict[int, bool] = {}

    def opens(target: Any) -> bool:
        if target is None or target == PLAYWRIGHT:
            return target == PLAYWRIGHT
        here, node, cls = target
        if id(node) not in opening:
            opening[id(node)] = False  # (a name built on itself opens nothing more)
            named = uses(node)
            names = [(name, find(name, here, cls)) for name in named | extra.get(id(node), set())]
            opening[id(node)] = PLAYWRIGHT in named or any(
                opens(it) or (it is None and name in BROWSER_NAMES) for name, it in names
            )
        return opening[id(node)]

    found, extra = [], {}
    for path, tree in files.items():
        if not path.name.startswith("test_"):
            continue
        whole = pytestmark(tree.body)
        tests_of = [(node, None) for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for cls in (node for node in tree.body if isinstance(node, ast.ClassDef) and node.name.startswith("Test")):
            own = whole | pytestmark(cls.body) | {m for d in cls.decorator_list for m in marked(d)}
            tests_of += [(node, cls) for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
            extra |= {id(node): own for node in cls.body}
        always = [(c, n, None) for c in conftests[path] for n in autouse(files[c].body)]
        always += [(path, n, None) for n in autouse(tree.body)]
        for node, cls in tests_of:
            extra.setdefault(id(node), whole)
            auto = always + [(path, n, cls) for n in autouse(cls.body)] if cls is not None else always
            if (
                node.name.startswith("test")
                and "in_a_browser" not in node.name
                and (opens((path, node, cls)) or any(opens(fixture) for fixture in auto))
            ):
                found.append(f"{path.relative_to(tests.parent).as_posix()}::{node.name}")
    return found


def test_every_test_that_opens_a_browser_has_the_browser_jobs_word_in_its_name():
    """B-3705, B-3715: CI's browser job, the only one with a Chromium, runs only ``-k in_a_browser``; elsewhere a
    browser test skips. A browser test named otherwise ran in no CI job (the review screen's account picker's, the
    fluid screens'), so a defect it catches got through every check."""
    found = _browser_tests_misnamed(ROOT / "tests")
    assert found == [], "name them test_in_a_browser_...:\n" + "\n".join(found)


# A tree of tests of its own for the rule (``_browser_tests_misnamed``): each way a test can get a Chromium, named
# without the browser job's word ("missed_..."), and the same ways named with it or not opening one at all.
PLANTED = {
    "conftest.py": '''
        import pytest

        @pytest.fixture(scope="module")
        def chromium():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                yield p.chromium.launch()
        ''',
    "helpers.py": '''
        from playwright.sync_api import sync_playwright as start

        def open_page():
            with start() as p:
                return p.chromium.launch().new_page()

        def plain():
            return 1
        ''',
    "web/conftest.py": '''
        import pytest

        @pytest.fixture
        def page_open(chromium):
            return chromium.new_page()

        @pytest.fixture
        def deeper(page_open):
            return page_open

        @pytest.fixture(params=["chromium"])
        def any_browser(request):
            return request.getfixturevalue(request.param)

        @pytest.fixture(params=[1, 2])
        def sized(chromium, request):
            return chromium, request.param

        @pytest.fixture(name="named_page")
        def _named_page(chromium):
            return chromium.new_page()
        ''',
    "web/test_planted.py": '''
        import playwright.sync_api as pw
        import pytest
        from playwright.sync_api import sync_playwright as sp

        from tests.helpers import open_page as opened, plain

        def test_missed_fixture_of_a_conftest(page_open):
            pass

        def test_missed_fixture_built_on_one_of_a_conftest(deeper):
            pass

        @pytest.mark.usefixtures("chromium")
        def test_missed_usefixtures():
            pass

        async def test_missed_async(chromium):
            pass

        def test_missed_aliased_import():
            with sp() as p:
                p.chromium.launch()

        def test_missed_module_aliased():
            with pw.sync_playwright() as p:
                p.chromium.launch()

        def test_missed_helper_of_another_module():
            opened()

        def test_missed_fixture_asked_by_name(request):
            request.getfixturevalue("chromium")

        def test_missed_parametrized_fixture(sized):
            pass

        def test_missed_fixture_given_its_name(named_page):
            pass

        def test_missed_fixture_parametrized_with_its_name(any_browser):
            pass

        class TestPlanted:
            def test_missed_method(self, chromium):
                pass

            def open(self):
                from playwright.sync_api import sync_playwright
                return sync_playwright()

            def test_missed_method_of_its_class(self):
                self.open()

        @pytest.mark.usefixtures("page_open")
        class TestMarked:
            def test_missed_class_usefixtures(self):
                pass

        def test_in_a_browser_named(page_open, deeper, any_browser):
            opened()

        async def test_in_a_browser_async(chromium):
            pass

        def test_plain_helper():
            assert plain() == 1
        ''',
    "web/test_module_marked.py": '''
        import pytest

        pytestmark = [pytest.mark.slow, pytest.mark.usefixtures("page_open")]

        @pytest.fixture
        def local_browser(chromium):
            return chromium

        def test_missed_module_pytestmark():
            pass
        ''',
    "web/test_shared.py": '''
        from tests.web import test_module_marked as other

        size, opened = 2, other.local_browser

        def test_missed_fixture_named_again_from_another_module(opened):
            pass
        ''',
    "web/test_own_browser.py": '''
        import pytest

        @pytest.fixture
        def page_open():  # this file's own, no browser: it is taken before the conftest's
            return None

        def test_a_fixture_of_the_files_own_named_as_a_browser_one(page_open):
            pass
        ''',
    "auto/conftest.py": '''
        import pytest

        @pytest.fixture(autouse=True)
        def always_a_page(chromium):
            return chromium.new_page()
        ''',
    "auto/test_autouse.py": '''
        def test_missed_autouse_fixture_of_a_conftest():
            pass
        ''',
    "web/test_class_autouse.py": '''
        import pytest

        class TestAlways:
            @pytest.fixture(autouse=True)
            def page_for_each(self, chromium):
                return chromium.new_page()

            def test_missed_autouse_fixture_of_its_class(self):
                pass

        def test_outside_the_class_opens_nothing():
            pass
        ''',
}  # fmt: skip


def test_the_naming_rule_finds_every_way_a_test_gets_a_browser(tmp_path):
    """B-3715: a test that gets a Chromium through a fixture of any conftest.py or of another module (imported or
    named again there), however far built on ``chromium``, a usefixtures mark (on it, its class or its module), an
    ``async def``, Playwright imported under any name, a helper of another module or of its class, a fixture asked by
    name, given its name (``name=``) or used by every test in its reach (``autouse``) is found; one named with the
    browser job's word, or a fixture of its own file of the same name that opens nothing, is not."""
    tests = tmp_path / "tests"
    for name, text in PLANTED.items():
        (tests / name).parent.mkdir(parents=True, exist_ok=True)
        (tests / name).write_text(textwrap.dedent(text), encoding="utf-8")
    (tests / "__init__.py").write_text("", encoding="utf-8")
    found = _browser_tests_misnamed(tests)
    planted = [f"tests/{name}::{test}" for name, text in PLANTED.items() if "/test_" in name
               for test in re.findall(r"def (test_missed_\w+)", text)]  # fmt: skip
    assert sorted(found) == sorted(planted)
