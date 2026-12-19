"""Tests for update_pins.py (nothing is fetched)."""

import io
import json
import tomllib
import unittest
from contextlib import redirect_stdout
from dataclasses import asdict
from unittest import mock

import update_pins
from tests.support import Folder
from update_pins import LookupFailed, Update, Upstream

OLD = "ab" * 20
NEW = "cd" * 20

GITHUB = f"""\
# An example, with comments that must stay.
id = "gh"
name = "GH"
summary = "From GitHub"
version = "1.0.0"  # the release
description = \"\"\"
version = "1.0.0"
[source]
\"\"\"

[source]
kind = "github"
repo = "someone/gh"
commit = "{OLD}"  # reviewed
subdir = "app"

[run]
script = "main.py"
"""

PYPI = """\
id = "py"
name = "Py"
summary = "From PyPI"
version = "1.2"

[source]
kind = "pypi"
package = "py-app"

[run]
module = "py_app"
class = "App"
"""

FILE = """\
id = "fl"
name = "Fl"
summary = "A file"
version = "1"

[source]
kind = "file"
url = "https://example.com/a.py"
sha256 = "00000000000000000000000000000000000000000000000000000000000000ab"

[run]
script = "a.py"
"""


class Fake(Upstream):
    """Upstream with answers to hand."""

    def __init__(self) -> None:
        super().__init__()
        self.pypi: dict[str, str | None | Exception] = {}
        self.github: dict[str, tuple[str, str] | None | Exception] = {}

    def pypi_latest(self, package: str) -> str | None:
        answer = self.pypi[package]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def github_latest(self, repo: str) -> tuple[str, str] | None:
        answer = self.github[repo]
        if isinstance(answer, Exception):
            raise answer
        return answer


def entry(text: str) -> dict[str, object]:
    """An entry, as read.

    :param text: Its TOML.
    """
    return tomllib.loads(text)


class Finding(unittest.TestCase):
    """Looking for a newer release."""

    def setUp(self) -> None:
        self.up = Fake()

    def test_github(self) -> None:
        """A newer release, and the commit that its tag names."""
        self.up.github["someone/gh"] = ("1.1.0", NEW)
        found, notes = update_pins.find_update(entry(GITHUB), self.up)
        self.assertEqual(notes, [])
        self.assertEqual(
            found,
            Update("gh", "github", "1.0.0", "1.1.0", OLD, NEW, repo="someone/gh"),
        )

    def test_pypi(self) -> None:
        """Only the version moves."""
        self.up.pypi["py-app"] = "1.10"
        found, _ = update_pins.find_update(entry(PYPI), self.up)
        assert found is not None
        self.assertEqual((found.old_version, found.new_version), ("1.2", "1.10"))
        self.assertEqual(found.package, "py-app")

    def test_nothing_newer(self) -> None:
        """The same, or older, or the same with a zero more."""
        for latest in ("1.2", "1.2.0", "1.1", "0.9"):
            with self.subTest(latest):
                self.up.pypi["py-app"] = latest
                self.assertEqual(
                    update_pins.find_update(entry(PYPI), self.up), (None, [])
                )

    def test_a_file_is_left_alone(self) -> None:
        """It has no upstream."""
        self.assertEqual(update_pins.find_update(entry(FILE), self.up), (None, []))

    def test_no_releases(self) -> None:
        """Said, and not guessed from the branch."""
        self.up.github["someone/gh"] = None
        found, notes = update_pins.find_update(entry(GITHUB), self.up)
        self.assertIsNone(found)
        self.assertEqual(notes, ["gh: it has no releases to follow"])

    def test_a_failed_lookup(self) -> None:
        """Said, and the others go on."""
        self.up.github["someone/gh"] = LookupFailed("HTTP 500")
        found, notes = update_pins.find_update(entry(GITHUB), self.up)
        self.assertIsNone(found)
        self.assertIn("HTTP 500", notes[0])

    def test_versions_that_cannot_be_compared(self) -> None:
        """Not guessed."""
        self.up.github["someone/gh"] = ("2.0.0-beta", NEW)
        found, notes = update_pins.find_update(entry(GITHUB), self.up)
        self.assertIsNone(found)
        self.assertIn("cannot compare", notes[0])

    def test_a_moved_tag(self) -> None:
        """The same release on a different commit is a warning, not an update."""
        self.up.github["someone/gh"] = ("1.0.0", NEW)
        found, notes = update_pins.find_update(entry(GITHUB), self.up)
        self.assertIsNone(found)
        self.assertIn("now names a different commit", notes[0])
        self.up.github["someone/gh"] = ("1.0.0", OLD)
        self.assertEqual(update_pins.find_update(entry(GITHUB), self.up), (None, []))


class Editing(unittest.TestCase):
    """Writing the new pin into the file."""

    def test_github(self) -> None:
        """Only the version and the commit, with the comments kept."""
        update = Update("gh", "github", "1.0.0", "1.1.0", OLD, NEW, repo="someone/gh")
        text = update_pins.edited(GITHUB, update)
        self.assertIn('version = "1.1.0"  # the release', text)
        self.assertIn(f'commit = "{NEW}"  # reviewed', text)
        self.assertIn("# An example, with comments that must stay.", text)
        self.assertEqual(text.replace("1.1.0", "1.0.0").replace(NEW, OLD), GITHUB)

    def test_the_text_of_a_description_is_not_taken_for_the_setting(self) -> None:
        """A line inside a string that looks like one is left alone."""
        update = Update("gh", "github", "1.0.0", "1.1.0", OLD, NEW, repo="someone/gh")
        text = update_pins.edited(GITHUB, update)
        self.assertEqual(
            tomllib.loads(text)["description"], 'version = "1.0.0"\n[source]\n'
        )

    def test_pypi(self) -> None:
        """The version alone."""
        update = Update("py", "pypi", "1.2", "1.3", package="py-app")
        text = update_pins.edited(PYPI, update)
        self.assertEqual(text, PYPI.replace('"1.2"', '"1.3"'))

    def test_a_line_that_is_not_there(self) -> None:
        """It stops, rather than guess."""
        update = Update("py", "pypi", "9.9", "10", package="py-app")
        with self.assertRaises(ValueError):
            update_pins.edited(PYPI, update)

    def test_a_check_that_the_edit_is_only_that(self) -> None:
        """If the only line that looks right is in a text, it is refused."""
        text = PYPI.replace('version = "1.2"', "version = '1.2'").replace(
            'summary = "From PyPI"',
            'summary = "x"\ndescription = """\nversion = "1.2"\n"""',
        )
        self.assertEqual(tomllib.loads(text)["version"], "1.2")
        update = Update("py", "pypi", "1.2", "1.3", package="py-app")
        with self.assertRaises(ValueError) as caught:
            update_pins.edited(text, update)
        self.assertIn("just the version", str(caught.exception))


class Reading(unittest.TestCase):
    """What propose.py is given."""

    def test_round_trip(self) -> None:
        """What is written is read."""
        update = Update("gh", "github", "1.0.0", "1.1.0", OLD, NEW, repo="someone/gh")
        self.assertEqual(Update.from_dict(asdict(update)), update)

    def test_what_is_refused(self) -> None:
        """Each is something that could do harm in a command or a link."""
        good = asdict(Update("py", "pypi", "1.2", "1.3", package="py-app"))
        cases = [
            {"new_version": "1.3; rm -rf /"},
            {"new_version": "1.3\n"},
            {"id": "Bad Id"},
            {"id": "../x"},
            {"package": "a b"},
            {"kind": "file"},
            {"kind": "github"},
            {"extra": "x"},
        ]
        for change in cases:
            with self.subTest(change):
                with self.assertRaises((ValueError, TypeError)):
                    Update.from_dict({**good, **change})
        with self.assertRaises(ValueError):
            Update.from_dict([])

    def test_the_words(self) -> None:
        """Made from checked parts."""
        update = Update("gh", "github", "1.0.0", "1.1.0", OLD, NEW, repo="someone/gh")
        self.assertEqual(update.branch, "bot/gh-1-1-0")
        self.assertEqual(update.title, "Update gh to 1.1.0")
        self.assertIn(f"compare/{OLD}...{NEW}", update.body)
        self.assertIn("Nobody has read it yet", update.body)
        pypi = Update("py", "pypi", "1.2", "1.3", package="py-app")
        self.assertIn("https://pypi.org/project/py-app/1.3/", pypi.body)


class Asking(unittest.TestCase):
    """The lookups, with the answers faked."""

    def upstream(self, answers: dict[str, object]) -> Upstream:
        """An Upstream whose ``get`` answers from a table.

        :param answers: Addresses and what they give.
        """
        up = Upstream()
        up.get = answers.get  # type: ignore[method-assign,assignment]
        return up

    def test_pypi_newest_stable(self) -> None:
        """Not a pre-release, a yanked release, or one with no files."""
        files = [{"yanked": False}]
        up = self.upstream(
            {
                "https://pypi.org/pypi/p/json": {
                    "releases": {
                        "1.0": files,
                        "1.5": files,
                        "2.0rc1": files,
                        "1.9": [{"yanked": True}],
                        "1.8": [],
                        "1.10": files,
                        "dev": files,
                    }
                }
            }
        )
        self.assertEqual(up.pypi_latest("p"), "1.10")
        self.assertIsNone(self.upstream({}).pypi_latest("p"))
        with self.assertRaises(LookupFailed):
            self.upstream({"https://pypi.org/pypi/p/json": {"nope": 1}}).pypi_latest(
                "p"
            )

    def test_github_tag_to_commit(self) -> None:
        """An annotated tag is followed to the commit."""
        base = "https://api.github.com/repos/o/r"
        up = self.upstream(
            {
                f"{base}/releases/latest": {"tag_name": "v1.4"},
                f"{base}/git/ref/tags/v1.4": {"object": {"type": "tag", "sha": OLD}},
                f"{base}/git/tags/{OLD}": {"object": {"type": "commit", "sha": NEW}},
            }
        )
        self.assertEqual(up.github_latest("o/r"), ("1.4", NEW))
        self.assertIsNone(self.upstream({}).github_latest("o/r"))

    def test_odd_answers(self) -> None:
        """Refused, not passed on."""
        base = "https://api.github.com/repos/o/r"
        for tag in ("bad tag", "../x", "", 5):
            with self.subTest(tag):
                up = self.upstream({f"{base}/releases/latest": {"tag_name": tag}})
                with self.assertRaises(LookupFailed):
                    up.github_latest("o/r")
        up = self.upstream(
            {
                f"{base}/releases/latest": {"tag_name": "1"},
                f"{base}/git/ref/tags/1": {"object": {"type": "commit", "sha": "x"}},
            }
        )
        with self.assertRaises(LookupFailed):
            up.github_latest("o/r")

    def test_only_two_hosts_are_asked(self) -> None:
        """And not over plain HTTP."""
        for url in ("https://example.com/x", "http://pypi.org/x", "file:///etc/passwd"):
            with self.subTest(url):
                with self.assertRaises(LookupFailed):
                    Upstream().get(url)

    def test_the_token_goes_only_to_github(self) -> None:
        """Not to PyPI."""
        seen: list[tuple[str, str | None]] = []

        class Response:
            """A response."""

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *_: object) -> None:
                return None

            def read(self, _: int) -> bytes:
                """The body."""
                return b"{}"

        up = Upstream("secret")
        for url in ("https://api.github.com/x", "https://pypi.org/x"):

            def opener(request: object, **_: object) -> Response:
                seen.append((request.full_url, request.get_header("Authorization")))  # type: ignore[attr-defined]
                return Response()

            with mock.patch.object(up.opener, "open", opener):
                up.get(url)
        self.assertEqual(
            seen,
            [
                ("https://api.github.com/x", "Bearer secret"),
                ("https://pypi.org/x", None),
            ],
        )


class Running(Folder):
    """The command."""

    def setUp(self) -> None:
        super().setUp()
        (self.apps / "gh.toml").write_text(GITHUB, encoding="utf-8")
        (self.apps / "py.toml").write_text(PYPI, encoding="utf-8")
        (self.apps / "fl.toml").write_text(FILE, encoding="utf-8")
        self.up = Fake()
        self.up.github["someone/gh"] = ("1.1.0", NEW)
        self.up.pypi["py-app"] = "1.3"
        self.trouble: list[str] = []
        for name, fake in (
            ("Upstream", lambda token: self.up),
            ("problems_online", self.online),
        ):
            patch = mock.patch.object(update_pins, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def online(self, text: str, update: Update) -> list[str]:
        """The fake online check.

        :param text: The edited entry.
        :param update: The update.
        """
        self.assertIn(update.new_version, text)
        return self.trouble

    def run_main(self, *args: str) -> tuple[int, str]:
        """Run the command.

        :param args: Its arguments.
        """
        out = io.StringIO()
        with redirect_stdout(out):
            code = update_pins.main(["--apps", str(self.apps), *args])
        return code, out.getvalue()

    def test_only_reports(self) -> None:
        """Nothing is written without --write."""
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("gh: 1.0.0 -> 1.1.0", out)
        self.assertIn("py: 1.2 -> 1.3", out)
        self.assertEqual((self.apps / "gh.toml").read_text(encoding="utf-8"), GITHUB)

    def test_writing(self) -> None:
        """The files are changed."""
        self.run_main("--write")
        self.assertIn(
            f'commit = "{NEW}"', (self.apps / "gh.toml").read_text(encoding="utf-8")
        )
        self.assertEqual((self.apps / "fl.toml").read_text(encoding="utf-8"), FILE)

    def test_the_list(self) -> None:
        """For propose.py."""
        target = self.root / "updates.json"
        self.run_main("--json", str(target))
        found = [
            Update.from_dict(item)
            for item in json.loads(target.read_text(encoding="utf-8"))
        ]
        self.assertEqual([one.id for one in found], ["gh", "py"])

    def test_one_application(self) -> None:
        """--only."""
        target = self.root / "updates.json"
        self.run_main("--only", "py", "--json", str(target))
        self.assertEqual(len(json.loads(target.read_text(encoding="utf-8"))), 1)

    def test_what_fails_the_check_is_not_proposed(self) -> None:
        """Said, and not listed."""
        self.trouble = ["the file is gone"]
        target = self.root / "updates.json"
        _, out = self.run_main("--json", str(target), "--write")
        self.assertIn("not proposed: the file is gone", out)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), [])
        self.assertEqual((self.apps / "gh.toml").read_text(encoding="utf-8"), GITHUB)

    def test_the_limit(self) -> None:
        """The rest wait."""
        target = self.root / "updates.json"
        _, out = self.run_main("--json", str(target), "--limit", "1")
        self.assertEqual(len(json.loads(target.read_text(encoding="utf-8"))), 1)
        self.assertIn("waits for a later run", out)

    def test_nothing_newer(self) -> None:
        """Said."""
        self.up.github["someone/gh"] = ("1.0.0", OLD)
        self.up.pypi["py-app"] = "1.2"
        self.assertIn("nothing is newer", self.run_main()[1])

    def test_notes_are_made_safe(self) -> None:
        """Nothing from outside can add a line to the log."""
        self.up.pypi["py-app"] = LookupFailed("HTTP 500\n::error::boom")
        _, out = self.run_main()
        self.assertNotIn("\n::error::", out)

    def test_the_output_for_the_workflow(self) -> None:
        """Whether there is anything to propose."""
        output = self.root / "output"
        with mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}):
            self.run_main()
        self.assertEqual(output.read_text(encoding="utf-8"), "found=true\n")
        self.up.github["someone/gh"] = ("1.0.0", OLD)
        self.up.pypi["py-app"] = "1.2"
        output.unlink()
        with mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}):
            self.run_main()
        self.assertEqual(output.read_text(encoding="utf-8"), "found=false\n")
