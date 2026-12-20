"""Tests for build_index.py (offline: nothing is fetched)."""

import hashlib
import io
import json
import tomllib
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from dasha import catalogue, net

import build_index
from tests.support import Folder

ENTRY = """\
id = "hello"
name = "Hello"
summary = "Says hello"
version = "1.0.0"
tags = ["demo"]

[source]
kind = "pypi"
package = "hello-dasha"

[run]
module = "hello_dasha"
class = "Hello"
"""


def with_min_python(version: str) -> str:
    """The first entry, saying which Python it needs.

    :param version: The Python.
    """
    return ENTRY.replace("tags =", f'min_python = "{version}"\ntags =', 1)


HASH = "ab" * 20
FILE_ENTRY = f"""\
id = "tool"
name = "Tool"
summary = "A script"
version = "2"

[source]
kind = "file"
url = "https://example.com/tool.py"
sha256 = "{"cd" * 32}"

[run]
script = "tool.py"
"""

GITHUB_ENTRY = f"""\
id = "gh"
name = "GH"
summary = "From GitHub"
version = "1"
requirements = ["rich==13.0.0"]

[source]
kind = "github"
repo = "someone/gh"
commit = "{HASH}"
subdir = "app"

[run]
script = "main.py"
"""


class Output(Folder):
    """A folder of entries, and one to write to."""

    def setUp(self) -> None:
        super().setUp()
        self.out = self.root / "site"

    def put(self, name: str, text: str) -> None:
        """Add a file to ``apps``.

        :param name: Its name.
        :param text: What is in it.
        """
        (self.apps / name).write_text(text, encoding="utf-8")

    def run_main(self, *args: str) -> tuple[int, str, str]:
        """Run the command.

        :param args: Its arguments.
        """
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = build_index.main(
                ["--apps", str(self.apps), "--out", str(self.out), *args]
            )
        return code, out.getvalue(), err.getvalue()


class Reading(Output):
    """Reading the entries."""

    def test_good_entries(self) -> None:
        """They are read, by id."""
        self.put("hello.toml", ENTRY)
        self.put(".gitkeep", "")
        found, problems = build_index.read_entries(self.apps)
        self.assertEqual((list(found), problems), (["hello"], []))
        self.assertEqual(found["hello"]["summary"], "Says hello")

    def test_no_folder_or_no_entries(self) -> None:
        """An empty catalogue is fine."""
        self.assertEqual(build_index.read_entries(self.apps), ({}, []))
        self.assertEqual(build_index.read_entries(self.root / "none"), ({}, []))

    def test_what_is_wrong(self) -> None:
        """Each is named, and the others are still read."""
        self.put("hello.toml", ENTRY)
        self.put("wrong.toml", ENTRY)  # named for another id
        self.put(
            "typo.toml", ENTRY.replace('id = "hello"', 'id = "typo"\nsumary = "x"')
        )
        self.put("broken.toml", "id = [")
        self.put("notes.txt", "hi")
        self.put("big.toml", "#" * (build_index.MAX_FILE + 1))
        found, problems = build_index.read_entries(self.apps)
        self.assertEqual(list(found), ["hello"])
        text = "\n".join(problems)
        self.assertIn('wrong.toml: the file must be named "hello.toml"', text)
        self.assertIn('typo.toml: unknown setting "sumary"', text)
        self.assertIn("broken.toml:", text)
        self.assertIn("notes.txt: only .toml files", text)
        self.assertIn("big.toml: larger than", text)
        self.assertEqual(len(problems), 5)

    def test_not_text(self) -> None:
        """A file that is not UTF-8."""
        (self.apps / "bad.toml").write_bytes(b"\xff\xfe")
        self.assertEqual(len(build_index.read_entries(self.apps)[1]), 1)

    def test_a_pin_that_is_not_a_commit(self) -> None:
        """The framework's checks apply: a branch is refused."""
        self.put("gh.toml", GITHUB_ENTRY.replace(HASH, "main"))
        _, problems = build_index.read_entries(self.apps)
        self.assertEqual(len(problems), 1)
        self.assertIn("gh.toml:", problems[0])

    def test_the_example_is_a_good_entry(self) -> None:
        """It is the one that is shown to authors."""
        example = Path(__file__).parent.parent / "examples"
        self.assertEqual(build_index.read_entries(example)[1], [])


class Building(Output):
    """Writing the site."""

    def test_the_index(self) -> None:
        """Sorted, and read by the desktop's own reader."""
        self.put("tool.toml", FILE_ENTRY)
        self.put("hello.toml", ENTRY)
        code, out, err = self.run_main()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 applications", out)
        body = (self.out / "index.json").read_bytes()
        entries, problems = catalogue.read_index(body)
        self.assertEqual(problems, [])
        self.assertEqual([entry.id for entry in entries], ["hello", "tool"])
        self.assertEqual(json.loads(body)["schema"], catalogue.SCHEMA)
        self.assertTrue(body.endswith(b"\n"))
        self.assertTrue((self.out / ".nojekyll").exists())

    def test_the_same_every_time(self) -> None:
        """So a change in the file is a change in the entries."""
        self.put("hello.toml", ENTRY)
        self.run_main()
        first = (self.out / "index.json").read_bytes()
        self.run_main()
        self.assertEqual((self.out / "index.json").read_bytes(), first)

    def test_the_page_escapes(self) -> None:
        """Text in an entry is not markup."""
        self.put("hello.toml", ENTRY.replace("Says hello", "<b>& hi</b>"))
        self.run_main()
        page = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn("&lt;b&gt;&amp; hi&lt;/b&gt;", page)
        self.assertNotIn("<b>", page)

    def test_nothing_is_written_when_something_is_wrong(self) -> None:
        """A catalogue is built whole or not at all."""
        self.put("hello.toml", ENTRY)
        self.put("bad.toml", "id = [")
        code, out, err = self.run_main()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("error: bad.toml:", err)
        self.assertFalse(self.out.exists())

    def test_an_empty_catalogue(self) -> None:
        """Builds an index with no applications."""
        code, _, _ = self.run_main()
        self.assertEqual(code, 0)
        data = json.loads((self.out / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(data, {"apps": [], "schema": catalogue.SCHEMA})


def served(files: dict[str, bytes]) -> bytes:
    """A GitHub archive of some files.

    :param files: Their paths in the repository, and contents.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, body in files.items():
            archive.writestr(f"gh-{HASH}/{name}", body)
    return buffer.getvalue()


class Online(Output):
    """Looking at what entries point at, with the network faked."""

    def setUp(self) -> None:
        super().setUp()
        self.pypi: dict[str, object] = {}
        self.files: dict[str, bytes] = {}
        for name, fake in (("fetch", self.fetch), ("download", self.download)):
            patch = mock.patch.object(net, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def fetch(self, url: str, **_: object) -> net.Fetched:
        """The fake ``net.fetch``, for PyPI.

        :param url: The address.
        """
        if url not in self.pypi:
            raise net.NetError("not found (404)")
        return net.Fetched(body=json.dumps(self.pypi[url]).encode(), etag=None)

    def download(
        self, url: str, destination: Path, *, sha256: str | None, **_: object
    ) -> int:
        """The fake ``net.download``.

        :param url: The address.
        :param destination: Where to put it.
        :param sha256: The digest wanted.
        """
        if url not in self.files:
            raise net.NetError("not found (404)")
        body = self.files[url]
        if sha256 is not None and sha256 != hashlib.sha256(body).hexdigest():
            raise net.NetError(
                "what arrived is not the file expected (its hash differs)"
            )
        destination.write_bytes(body)
        return len(body)

    def problems(self, text: str) -> list[str]:
        """What is found online of an entry.

        :param text: Its TOML.
        """
        entry = catalogue.parse_entry(tomllib.loads(text))
        return build_index.check_online(entry)

    def test_pypi(self) -> None:
        """A release that exists can be installed."""
        url = "https://pypi.org/pypi/hello-dasha/1.0.0/json"
        self.assertEqual(
            self.problems(ENTRY), ["hello-dasha 1.0.0 is not on PyPI (not found (404))"]
        )
        self.pypi[url] = {"urls": [{"yanked": False}]}
        self.assertEqual(self.problems(ENTRY), [])
        self.pypi[url] = {"urls": [{"yanked": True}]}
        self.assertIn("yanked", self.problems(ENTRY)[0])
        self.pypi[url] = {"urls": []}
        self.assertIn("no files", self.problems(ENTRY)[0])

    def test_a_python_the_release_does_not_support(self) -> None:
        """What the entry says it works with must be allowed by the release."""
        url = "https://pypi.org/pypi/hello-dasha/1.0.0/json"
        self.pypi[url] = {"urls": [{}], "info": {"requires_python": ">=3.13"}}
        found = self.problems(ENTRY)
        self.assertEqual(len(found), 1)
        self.assertIn(
            "needs Python >=3.13, but this entry works with Python 3.12", found[0]
        )
        self.assertIn("Dasha Framework", found[0])
        found = self.problems(with_min_python("3.12.2"))
        self.assertIn("Python 3.12.2 (its min_python)", found[0])
        found = self.problems(with_min_python("3.13"))
        self.assertEqual(found, [])

    def test_what_a_release_says_it_needs(self) -> None:
        """Ranges, wildcards and nothing at all."""
        url = "https://pypi.org/pypi/hello-dasha/1.0.0/json"
        for requires, fine in (
            (None, True),
            ("", True),
            (">=3.9", True),
            (">=3.8,<4", True),
            ("~=3.10", True),
            (">=3.12.1", False),
            ("<3.12", False),
            ("!=3.12.*", False),
        ):
            with self.subTest(requires=requires):
                self.pypi[url] = {"urls": [{}], "info": {"requires_python": requires}}
                self.assertEqual(self.problems(ENTRY) == [], fine)

    def test_a_requirement_is_held_to_it_too(self) -> None:
        """A pinned dependency that needs a newer Python is found as well."""
        self.files[f"https://github.com/someone/gh/archive/{HASH}.zip"] = served(
            {"app/main.py": b"print(1)\n"}
        )
        self.pypi["https://pypi.org/pypi/rich/13.0.0/json"] = {
            "urls": [{}],
            "info": {"requires_python": ">=3.14"},
        }
        found = self.problems(GITHUB_ENTRY)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("rich 13.0.0 needs Python >=3.14"))

    def test_a_specifier_that_cannot_be_understood(self) -> None:
        """Said, rather than passed or crashed on."""
        url = "https://pypi.org/pypi/hello-dasha/1.0.0/json"
        for requires in ("three", ">=3.x", "===3.12", "~=3", ">=3.12.*"):
            with self.subTest(requires=requires):
                self.pypi[url] = {"urls": [{}], "info": {"requires_python": requires}}
                found = self.problems(ENTRY)
                self.assertEqual(len(found), 1)
                self.assertIn("cannot be checked here", found[0])

    def test_requirements_are_looked_at_too(self) -> None:
        """Each must exist."""
        self.files[f"https://github.com/someone/gh/archive/{HASH}.zip"] = served(
            {"app/main.py": b"print(1)\n"}
        )
        found = self.problems(GITHUB_ENTRY)
        self.assertEqual(found, ["rich 13.0.0 is not on PyPI (not found (404))"])
        self.pypi["https://pypi.org/pypi/rich/13.0.0/json"] = {"urls": [{}]}
        self.assertEqual(self.problems(GITHUB_ENTRY), [])

    def test_github(self) -> None:
        """The commit is fetched, unpacked as the desktop will, and looked in."""
        self.pypi["https://pypi.org/pypi/rich/13.0.0/json"] = {"urls": [{}]}
        url = f"https://github.com/someone/gh/archive/{HASH}.zip"
        self.assertIn("not found", self.problems(GITHUB_ENTRY)[0])
        self.files[url] = served({"app/other.py": b"x = 1\n"})
        self.assertIn("main.py is not in someone/gh", self.problems(GITHUB_ENTRY)[0])
        self.files[url] = served({"app/main.py": b"def (:\n"})
        self.assertIn("cannot be read as Python", self.problems(GITHUB_ENTRY)[0])
        self.files[url] = served({"app/main.py": b"x = 1\n"})
        self.assertEqual(self.problems(GITHUB_ENTRY), [])

    def test_github_that_is_unsafe(self) -> None:
        """An archive the desktop would refuse is refused here."""
        self.pypi["https://pypi.org/pypi/rich/13.0.0/json"] = {"urls": [{}]}
        self.files[f"https://github.com/someone/gh/archive/{HASH}.zip"] = b"not a zip"
        self.assertIn("not a usable zip", self.problems(GITHUB_ENTRY)[0])

    def test_github_module(self) -> None:
        """It must be something pip can install, with the module in it."""
        text = GITHUB_ENTRY.replace('script = "main.py"', 'module = "pkg"\nclass = "A"')
        text = text.replace('requirements = ["rich==13.0.0"]\n', "")
        url = f"https://github.com/someone/gh/archive/{HASH}.zip"
        self.files[url] = served({"app/pkg/__init__.py": b""})
        self.assertIn("pip can install", self.problems(text)[0])
        self.files[url] = served({"app/pyproject.toml": b"", "app/other.py": b""})
        self.assertIn('"pkg" is not in the repository', self.problems(text)[0])
        self.files[url] = served({"app/pyproject.toml": b"", "app/src/pkg/a.py": b""})
        self.assertEqual(self.problems(text), [])

    def test_file(self) -> None:
        """The hash is checked, as the desktop checks it."""
        url = "https://example.com/tool.py"
        self.assertIn("not found", self.problems(FILE_ENTRY)[0])
        self.files[url] = b"x = 1\n"
        self.assertIn("hash differs", self.problems(FILE_ENTRY)[0])
        body = b"x = 1\n"
        digest = hashlib.sha256(body).hexdigest()
        self.assertEqual(self.problems(FILE_ENTRY.replace("cd" * 32, digest)), [])

    def test_online_mode_fails_the_build(self) -> None:
        """The problem names the entry; nothing is written."""
        self.put("hello.toml", ENTRY)
        code, _, err = self.run_main("--online")
        self.assertEqual(code, 1)
        self.assertIn("error: hello.toml: hello-dasha 1.0.0 is not on PyPI", err)
        self.assertFalse(self.out.exists())
        self.pypi["https://pypi.org/pypi/hello-dasha/1.0.0/json"] = {"urls": [{}]}
        self.assertEqual(self.run_main("--online")[0], 0)


class Specifiers(unittest.TestCase):
    """``python_meets``."""

    def test_meets(self) -> None:
        """Operators, padding and wildcards."""
        for python, requires, expected in (
            ("3.12", ">=3.9", True),
            ("3.12", ">=3.13", False),
            ("3.12", ">3.12", False),
            ("3.12", "<=3.12.0", True),
            ("3.12", "==3.12", True),
            ("3.12", "==3.12.0", True),
            ("3.12", "==3.*", True),
            ("3.12", "==3.12.*", True),
            ("3.12", "==3.11.*", False),
            ("3.12", "!=3.12.*", False),
            ("3.12", "~=3.10", True),
            ("3.12", "~=3.13", False),
            ("3.12", "~=3.12.1", False),
            ("3.12.1", "~=3.12.1", True),
            ("3.12", ">= 3.9 , < 4", True),
            ("3.12", ">=3.9,<3.12", False),
            ("3.9", ">=3.10", False),
        ):
            with self.subTest(python=python, requires=requires):
                self.assertEqual(build_index.python_meets(python, requires), expected)

    def test_what_is_not_understood(self) -> None:
        """Raises ValueError."""
        for python, requires in (
            ("3.12", "three"),
            ("3.12", ""),
            ("3.12", ">=3.12,"),
            ("3.12", "===3.12"),
            ("3.12", "~=3"),
            ("3.12", ">=3.12.*"),
            ("3.12rc1", ">=3.9"),
        ):
            with self.subTest(python=python, requires=requires):
                with self.assertRaises(ValueError):
                    build_index.python_meets(python, requires)
