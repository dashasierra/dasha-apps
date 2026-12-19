"""Tests for propose.py: the commands are recorded, not run."""

import io
import json
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict

import propose
from tests.support import Folder
from tests.test_update_pins import GITHUB, NEW, OLD, PYPI
from update_pins import Update

GH = Update("gh", "github", "1.0.0", "1.1.0", OLD, NEW, repo="someone/gh")
PY = Update("py", "pypi", "1.2", "1.3", package="py-app")


class Recorder:
    """A fake for running commands."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.prs: list[dict[str, object]] = []
        """Open pull requests, as ``gh pr list`` gives them."""
        self.had: set[str] = set()
        """Branches that have a pull request, open or not."""
        self.fail_on: str | None = None

    def __call__(self, command: list[str]) -> str:
        self.calls.append(command)
        if self.fail_on and command[:2] == self.fail_on.split():
            raise subprocess.CalledProcessError(1, command)
        if command[:3] == ["gh", "pr", "list"]:
            if "--head" in command:
                branch = command[command.index("--head") + 1]
                return json.dumps([{"number": 1}] if branch in self.had else [])
            return json.dumps(self.prs)
        return ""

    def words(self) -> list[str]:
        """Each call, as a line."""
        return [" ".join(call[:3]) for call in self.calls]


class Proposing(Folder):
    """Opening pull requests."""

    def setUp(self) -> None:
        super().setUp()
        (self.apps / "gh.toml").write_text(GITHUB, encoding="utf-8")
        (self.apps / "py.toml").write_text(PYPI, encoding="utf-8")
        self.rec = Recorder()
        self.said: list[str] = []
        self.proposer = propose.Proposer(self.rec, self.apps, "main", self.said.append)

    def test_the_steps(self) -> None:
        """A branch from the base, the change, a commit, a push, a pull request."""
        self.assertTrue(self.proposer.propose(PY))
        self.assertEqual(
            self.rec.words(),
            [
                "gh pr list",
                "git switch --create",
                "git add --",
                "git -c user.name=dasha-apps-bot",
                "git push origin",
                "gh pr create",
                "git switch --force",
                "git branch --delete",
                "gh pr list",
            ],
        )
        switch = self.rec.calls[1]
        self.assertEqual(switch[-3:], ["bot/py-1-3", "--no-track", "origin/main"])
        create = self.rec.calls[5]
        self.assertEqual(create[create.index("--title") + 1], "Update py to 1.3")
        self.assertEqual(create[create.index("--head") + 1], "bot/py-1-3")
        self.assertIn('version = "1.3"', (self.apps / "py.toml").read_text("utf-8"))
        self.assertEqual(self.said[0], "py 1.3: opened")

    def test_the_text_is_in_files_not_in_commands(self) -> None:
        """Nothing long or from outside is on a command line."""
        self.proposer.propose(PY)
        for call in self.rec.calls:
            for argument in call:
                self.assertNotIn("Nobody has read it", argument)

    def test_one_that_has_a_pull_request(self) -> None:
        """Open, merged or closed: it is not proposed again."""
        self.rec.had.add("bot/py-1-3")
        self.assertFalse(self.proposer.propose(PY))
        self.assertEqual(self.rec.words(), ["gh pr list"])
        self.assertIn("a pull request already", self.said[0])

    def test_an_older_one_is_closed(self) -> None:
        """Only for the same application."""
        self.rec.prs = [
            {"number": 4, "headRefName": "bot/py-1-2-1"},
            {"number": 5, "headRefName": "bot/py-1-3"},
            {"number": 6, "headRefName": "bot/pyx-1-0"},
            {"number": 7, "headRefName": "feature"},
        ]
        self.proposer.propose(PY)
        closes = [call for call in self.rec.calls if call[:3] == ["gh", "pr", "close"]]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0][3], "4")
        self.assertIn("--delete-branch", closes[0])

    def test_a_failure_is_cleaned_up(self) -> None:
        """Back on the base, and the branch is dropped."""
        self.rec.fail_on = "git push"
        with self.assertRaises(subprocess.CalledProcessError):
            self.proposer.propose(PY)
        self.assertEqual(
            self.rec.words()[-2:], ["git switch --force", "git branch --delete"]
        )

    def test_a_pin_that_cannot_be_edited(self) -> None:
        """Nothing is committed."""
        (self.apps / "py.toml").write_text(
            PYPI.replace('"1.2"', '"1.1"'), encoding="utf-8"
        )
        with self.assertRaises(ValueError):
            self.proposer.propose(PY)
        self.assertNotIn("git add --", self.rec.words())
        self.assertEqual(self.rec.words()[-1], "git branch --delete")


class Running(Folder):
    """The command."""

    def setUp(self) -> None:
        super().setUp()
        (self.apps / "py.toml").write_text(PYPI, encoding="utf-8")
        self.rec = Recorder()

    def run_main(self, text: str) -> tuple[int, str]:
        """Run it on a file.

        :param text: What is in the file.
        """
        (self.root / "updates.json").write_text(text, encoding="utf-8")
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = propose.main(
                [
                    str(self.root / "updates.json"),
                    "--apps",
                    str(self.root / "apps"),
                ],
                self.rec,
            )
        return code, err.getvalue()

    def test_it_works_through_the_list(self) -> None:
        """Each is opened."""
        code, _ = self.run_main(json.dumps([asdict(PY)]))
        self.assertEqual(code, 0)
        self.assertIn("gh pr create", self.rec.words())

    def test_nothing_to_do(self) -> None:
        """An empty list."""
        self.assertEqual(self.run_main("[]"), (0, ""))
        self.assertEqual(self.rec.calls, [])

    def test_a_list_that_is_not_right(self) -> None:
        """Nothing at all is run."""
        bad = asdict(PY) | {"new_version": "1.3; echo"}
        for text in ("{", "{}", json.dumps([bad]), json.dumps([asdict(PY), 5])):
            with self.subTest(text[:20]):
                code, err = self.run_main(text)
                self.assertEqual(code, 1)
                self.assertIn("error:", err)
        self.assertEqual(self.rec.calls, [])

    def test_one_failing_does_not_stop_the_rest(self) -> None:
        """But the run is marked failed."""
        (self.root / "apps" / "gh.toml").write_text(GITHUB, encoding="utf-8")
        self.rec.fail_on = "git push"
        code, err = self.run_main(json.dumps([asdict(GH), asdict(PY)]))
        self.assertEqual(code, 1)
        self.assertEqual(err.count("error:"), 2)
        self.assertEqual(self.rec.words().count("git push origin"), 2)
