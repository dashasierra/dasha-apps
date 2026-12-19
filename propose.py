"""Opens a pull request for each update that ``update_pins.py --json`` listed.

One branch and one pull request for each application and version, made with
``git`` and the ``gh`` command (no shell: the arguments are a list). Everything
written into a branch name, title or text is made from fields that
``Update.from_dict`` has checked, so a release's name cannot become a command.

A release that has a pull request already (open, merged or closed) is not
proposed again, so a pull request that is closed is not opened again. A pull
request for an older release of the same application is closed when a newer one
is opened.

Only the standard library is imported.
"""

import argparse
import json
import subprocess  # nosec B404
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from update_pins import Update, edited

Runner = Callable[[list[str]], str]
"""Runs a command, and gives what it printed; raises if it fails."""

IDENTITY = [
    "-c",
    "user.name=dasha-apps-bot",
    "-c",
    "user.email=dasha-apps-bot@users.noreply.github.com",
]


def run(command: list[str]) -> str:
    """Run a command, with no shell.

    :param command: The program and its arguments.
    """
    done = subprocess.run(  # nosec B603
        command, check=True, capture_output=True, text=True, timeout=180
    )
    return done.stdout


class Proposer:
    """Opens the pull requests.

    :param runner: How to run commands.
    :param apps: The folder of entries.
    :param base: The branch to propose changes to.
    :param say: Where to say what is done.
    """

    def __init__(
        self,
        runner: Runner,
        apps: Path,
        base: str,
        say: Callable[[str], None] = print,
    ) -> None:
        self.run = runner
        self.apps = apps
        self.base = base
        self.say = say

    def exists(self, branch: str) -> bool:
        """Whether there is, or was, a pull request from a branch.

        :param branch: Its name.
        """
        listed = json.loads(
            self.run(
                [
                    "gh",
                    "pr",
                    "list",
                    "--head",
                    branch,
                    "--state",
                    "all",
                    "--json",
                    "number",
                ]
            )
        )
        return bool(listed)

    def superseded(self, update: Update) -> list[int]:
        """The open pull requests for older releases of the same application.

        :param update: The new release.
        """
        listed = json.loads(
            self.run(
                [
                    "gh",
                    "pr",
                    "list",
                    "--state",
                    "open",
                    "--json",
                    "number,headRefName",
                    "--limit",
                    "100",
                ]
            )
        )
        return [
            item["number"]
            for item in listed
            if item["headRefName"].startswith(f"bot/{update.id}-")
            and item["headRefName"] != update.branch
        ]

    def propose(self, update: Update) -> bool:
        """Open the pull request for an update.

        :param update: What to propose.
        :returns: Whether one was opened.
        """
        if self.exists(update.branch):
            self.say(f"{update.id} {update.new_version}: it has a pull request already")
            return False
        path = self.apps / f"{update.id}.toml"
        start = f"origin/{self.base}"
        self.run(["git", "switch", "--create", update.branch, "--no-track", start])
        try:
            path.write_text(
                edited(path.read_text(encoding="utf-8"), update),
                encoding="utf-8",
                newline="\n",
            )
            self.run(["git", "add", "--", str(path)])
            with tempfile.TemporaryDirectory() as folder:
                message = Path(folder) / "message"
                message.write_text(update.title + "\n", encoding="utf-8")
                body = Path(folder) / "body.md"
                body.write_text(update.body, encoding="utf-8")
                self.run(["git", *IDENTITY, "commit", "--file", str(message)])
                self.run(["git", "push", "origin", update.branch])
                self.run(
                    [
                        "gh",
                        "pr",
                        "create",
                        "--base",
                        self.base,
                        "--head",
                        update.branch,
                        "--title",
                        update.title,
                        "--body-file",
                        str(body),
                    ]
                )
        finally:
            self.run(["git", "switch", "--force", "--detach", start])
            try:
                self.run(["git", "branch", "--delete", "--force", update.branch])
            except subprocess.CalledProcessError:
                pass  # nothing to clean up
        self.say(f"{update.id} {update.new_version}: opened")
        for number in self.superseded(update):
            self.run(
                [
                    "gh",
                    "pr",
                    "close",
                    str(number),
                    "--delete-branch",
                    "--comment",
                    f"Superseded by {update.new_version}.",
                ]
            )
            self.say(f"{update.id}: closed #{number}, which is for an older release")
        return True


def main(argv: list[str] | None = None, runner: Runner = run) -> int:
    """Open a pull request for each update in a file.

    :param argv: The arguments, or ``None`` for those of the command line.
    :param runner: How to run commands.
    :returns: The exit status: 1 if any could not be opened.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    parser.add_argument("updates", type=Path, help="the file --json wrote")
    parser.add_argument("--apps", type=Path, default=Path("apps"))
    parser.add_argument("--base", default="master", help="the branch to propose to")
    args = parser.parse_args(argv)
    try:
        listed = json.loads(args.updates.read_text(encoding="utf-8"))
        if not isinstance(listed, list):
            raise ValueError("it is not a list")
        updates = [Update.from_dict(item) for item in listed]
    except (OSError, ValueError, TypeError) as error:
        print(f"error: {args.updates}: {error}", file=sys.stderr)
        return 1
    proposer = Proposer(runner, args.apps, args.base)
    failed = 0
    for update in updates:
        try:
            proposer.propose(update)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failed += 1
            print(f"error: {update.id} {update.new_version}: {error}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
