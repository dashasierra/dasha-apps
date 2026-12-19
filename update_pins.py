"""Finds newer releases of the applications in apps/, and writes them in.

For a ``pypi`` entry, the newest stable release on PyPI. For a ``github``
entry, the newest release of the repository, as the commit that its tag
names. A ``file`` entry has no upstream to ask, so it is left alone.

Nothing is installed or run: releases are looked up, the entry's file is edited
(only its ``version`` and ``commit`` lines), and, unless ``--no-check``, the
edited entry is checked online as ``build_index.py --online`` does. What passes
can be written (``--write``) or listed for ``propose.py`` (``--json``). A pull
request is still reviewed by a person: this only saves finding the new pin.

Only the standard library is imported here, apart from ``build_index`` (for the
check), which is imported when it is needed.
"""

import argparse
import copy
import itertools
import json
import os
import re
import sys
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

HOSTS = frozenset({"api.github.com", "pypi.org"})
"""The only hosts asked, whatever a redirect says."""

MAX_ANSWER = 8 * 1024 * 1024
"""The most bytes read of an answer."""

TIMEOUT = 30.0

_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,31}")
_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,39}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_NUMBERS = re.compile(r"[vV]?(\d+(?:\.\d+)*)")
_STABLE = re.compile(r"\d+(?:\.\d+)*")
_TABLE = re.compile(r"\s*\[\[?\s*([^\]]*?)\s*\]\]?\s*(#.*)?$")


class LookupFailed(Exception):
    """An answer could not be had, or was not understood."""


@dataclass(frozen=True)
class Update:  # pylint: disable=too-many-instance-attributes
    """A newer release of one application."""

    id: str
    kind: str
    """``pypi`` or ``github``."""
    old_version: str
    new_version: str
    old_commit: str = ""
    new_commit: str = ""
    repo: str = ""
    package: str = ""

    @staticmethod
    def from_dict(data: object) -> "Update":
        """Read one that was written by ``asdict``, refusing anything odd.

        :param data: What was read from JSON.
        """
        if not isinstance(data, dict) or set(data) != {
            "id",
            "kind",
            "old_version",
            "new_version",
            "old_commit",
            "new_commit",
            "repo",
            "package",
        }:
            raise ValueError("an update must have exactly the expected fields")
        found = Update(**data)
        checks = [
            (_ID, found.id),
            (_VERSION, found.old_version),
            (_VERSION, found.new_version),
        ]
        if found.kind == "github":
            checks += [
                (_REPO, found.repo),
                (_COMMIT, found.old_commit),
                (_COMMIT, found.new_commit),
            ]
        elif found.kind == "pypi":
            checks.append((_PACKAGE, found.package))
        else:
            raise ValueError(f"cannot update a {found.kind[:20]!r} entry")
        for pattern, text in checks:
            if not isinstance(text, str) or pattern.fullmatch(text) is None:
                raise ValueError(f"unusable value {str(text)[:40]!r}")
        return found

    @property
    def branch(self) -> str:
        """The branch to propose it on."""
        return f"bot/{self.id}-{re.sub('[^A-Za-z0-9-]', '-', self.new_version)}"

    @property
    def title(self) -> str:
        """The title of its pull request, and commit."""
        return f"Update {self.id} to {self.new_version}"

    @property
    def body(self) -> str:
        """The text of its pull request."""
        if self.kind == "github":
            links = (
                f"- Changes: https://github.com/{self.repo}/compare/"
                f"{self.old_commit}...{self.new_commit}\n"
                f"- Release: https://github.com/{self.repo}/releases/tag/"
                f"{urllib.parse.quote(self.new_version)}\n"
                f"- New commit: `{self.new_commit}`"
            )
        else:
            links = (
                f"- Release: https://pypi.org/project/{self.package}/"
                f"{self.new_version}/\n"
                f"- Files: https://pypi.org/project/{self.package}/"
                f"{self.new_version}/#files"
            )
        return f"""\
Moves **{self.id}** from {self.old_version} to {self.new_version}.

{links}

A program found this release. **Nobody has read it yet**: it is the newest \
release, and the entry still installs what it did before until this is merged.

- [ ] I read what changed since {self.old_version}, and the code at the new pin
- [ ] It still does what its summary says, and nothing it does not say
- [ ] A new dependency, or a new permission or network use, is explained in its description
- [ ] The `requirements` in the entry are still the ones it needs (this changes only the version and pin)
"""


# What is asked of GitHub and PyPI


class _SameHosts(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to one of ``HOSTS``, over HTTPS."""

    def redirect_request(  # type: ignore[no-untyped-def]  # pylint: disable=too-many-positional-arguments,too-many-arguments
        self, req, fp, code, msg, headers, newurl
    ):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme != "https" or parts.hostname not in HOSTS:
            raise urllib.error.HTTPError(newurl, code, "redirect refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Upstream:
    """Asks GitHub and PyPI about releases.

    :param token: A GitHub token, sent only to ``api.github.com``.
    """

    def __init__(self, token: str | None = None) -> None:
        self.token = token
        self.opener = urllib.request.build_opener(_SameHosts)

    def get(self, url: str) -> Any:
        """Get a JSON answer; ``None`` if there is no such thing.

        :param url: An ``https`` address on one of ``HOSTS``.
        """
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in HOSTS:
            raise LookupFailed("not an address that is asked")
        headers = {"Accept": "application/json", "User-Agent": "dasha-apps-bot"}
        if self.token and parts.hostname == "api.github.com":
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, headers=headers)
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                body = response.read(MAX_ANSWER + 1)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise LookupFailed(f"HTTP {error.code}") from error
        except (urllib.error.URLError, OSError) as error:
            raise LookupFailed(f"cannot connect ({type(error).__name__})") from error
        if len(body) > MAX_ANSWER:
            raise LookupFailed("the answer is too large")
        try:
            return json.loads(body)
        except ValueError as error:
            raise LookupFailed("the answer is not JSON") from error

    def pypi_latest(self, package: str) -> str | None:
        """The newest stable release that has a file that is not yanked.

        :param package: The project.
        """
        data = self.get(f"https://pypi.org/pypi/{urllib.parse.quote(package)}/json")
        if data is None:
            return None
        releases = data.get("releases") if isinstance(data, dict) else None
        if not isinstance(releases, dict):
            raise LookupFailed("PyPI's answer was not understood")
        best: tuple[tuple[int, ...], str] | None = None
        for version, files in releases.items():
            if not (
                isinstance(version, str)
                and _STABLE.fullmatch(version)
                and isinstance(files, list)
                and any(isinstance(f, dict) and not f.get("yanked") for f in files)
            ):
                continue
            numbers = _numbers(version)
            if numbers is not None and (best is None or numbers > best[0]):
                best = (numbers, version)
        return best[1] if best else None

    def github_latest(self, repo: str) -> tuple[str, str] | None:
        """The newest release (not a draft or a pre-release), and its commit.

        :param repo: ``owner/name``.
        :returns: Its version (the tag, without a leading ``v``) and the full
            hash of the commit the tag names; ``None`` if there is no release.
        """
        base = f"https://api.github.com/repos/{repo}"
        release = self.get(f"{base}/releases/latest")
        if release is None:
            return None
        tag = release.get("tag_name") if isinstance(release, dict) else None
        if not isinstance(tag, str) or _TAG.fullmatch(tag) is None:
            raise LookupFailed("the release's tag was not understood")
        ref = self.get(f"{base}/git/ref/tags/{urllib.parse.quote(tag)}")
        for _ in range(3):  # a tag can name a tag object, which names the commit
            target = ref.get("object") if isinstance(ref, dict) else None
            if not isinstance(target, dict):
                raise LookupFailed("the tag was not understood")
            sha, kind = target.get("sha"), target.get("type")
            if not isinstance(sha, str) or _COMMIT.fullmatch(sha) is None:
                raise LookupFailed("the tag's commit was not understood")
            if kind == "commit":
                return re.sub(r"^[vV](?=\d)", "", tag), sha
            ref = self.get(f"{base}/git/tags/{sha}")
        raise LookupFailed("the tag names too many tags")


# Finding and writing updates


def _numbers(version: str) -> tuple[int, ...] | None:
    """A version as numbers to compare, or ``None`` if it is not plain.

    :param version: Such as ``1.2.0`` or ``v1.2``.
    """
    found = _NUMBERS.fullmatch(version)
    if found is None:
        return None
    numbers = [int(part) for part in found.group(1).split(".")]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def _latest(source: dict[str, Any], upstream: Upstream) -> tuple[str, str] | None:
    """The newest release of a source, and its commit (``""`` for PyPI).

    :param source: The entry's ``source`` table.
    :param upstream: Whom to ask.
    :raises LookupFailed: If it could not be asked.
    """
    if source["kind"] == "pypi":
        version = upstream.pypi_latest(source["package"])
        return (version, "") if version else None
    return upstream.github_latest(source["repo"])


def _newer(data: dict[str, Any], latest: str, commit: str) -> str | None:
    """Whether a release is newer; ``""`` if it is, else a note or ``None``.

    :param data: The entry.
    :param latest: The release's version.
    :param commit: Its commit, or ``""``.
    """
    app_id, pinned = data["id"], data["source"].get("commit", "")
    old, new = _numbers(data["version"]), _numbers(latest)
    if old is None or new is None:
        return f"{app_id}: cannot compare {data['version'][:20]} with {latest[:20]}"
    if new == old and commit and commit != pinned:
        return (
            f"{app_id}: the release {latest} now names a different commit "
            f"({commit[:10]}) than the one pinned ({pinned[:10]}): look at why"
        )
    return "" if new > old else None


def find_update(
    data: dict[str, Any], upstream: Upstream
) -> tuple[Update | None, list[str]]:
    """Look for a newer release of an application.

    :param data: Its entry.
    :param upstream: Whom to ask.
    :returns: The update, if there is one, and anything that should be said.
    """
    app_id, source = data["id"], data["source"]
    if source["kind"] not in ("pypi", "github"):
        return None, []
    try:
        found = _latest(source, upstream)
    except LookupFailed as error:
        return None, [f"{app_id}: cannot look up its releases: {error}"]
    if found is None:
        return None, [f"{app_id}: it has no releases to follow"]
    latest, commit = found
    verdict = _newer(data, latest, commit)
    if verdict is None:
        return None, []
    if verdict:
        return None, [verdict]
    return (
        Update(
            id=app_id,
            kind=source["kind"],
            old_version=data["version"],
            new_version=latest,
            old_commit=source.get("commit", ""),
            new_commit=commit,
            repo=source.get("repo", ""),
            package=source.get("package", ""),
        ),
        [],
    )


def _candidates(lines: list[str], section: str, key: str, old: str) -> list[int]:
    """The lines that look like ``key = "old"`` in a section.

    There can be more than one: a text may hold a line that looks like it.

    :param lines: The file's lines.
    :param section: The table to look in, or ``""`` for the top.
    :param key: The setting.
    :param old: Its value now.
    """
    pattern = _line(key, old)
    current, found = "", []
    for number, line in enumerate(lines):
        if (table := _TABLE.match(line)) is not None:
            current = table.group(1)
        elif current == section and pattern.match(line):
            found.append(number)
    return found


def _line(key: str, value: str) -> re.Pattern[str]:
    """A pattern for a setting's line, keeping what follows the value.

    :param key: The setting.
    :param value: Its value.
    """
    return re.compile(rf'(\s*{key}\s*=\s*)"{re.escape(value)}"(\s*(?:#.*)?)$')


def edited(text: str, update: Update) -> str:
    """The entry's text with the new version and pin, and nothing else changed.

    Each possible line is tried, and the result is accepted only if reading it
    gives the entry as it was but for the version and the pin.

    :param text: The entry's file.
    :param update: What to change.
    :raises ValueError: If no way of editing gives exactly that.
    """
    expected = copy.deepcopy(tomllib.loads(text))
    expected["version"] = update.new_version
    changes = [("", "version", update.old_version, update.new_version)]
    if update.kind == "github":
        expected["source"]["commit"] = update.new_commit
        changes.append(("source", "commit", update.old_commit, update.new_commit))
    lines = text.split("\n")
    options = [_candidates(lines, *change[:3]) for change in changes]
    for choice in itertools.product(*options):
        trial = list(lines)
        for number, (_, key, old, new) in zip(choice, changes):
            found = _line(key, old).match(trial[number])
            assert found is not None
            trial[number] = f'{found.group(1)}"{new}"{found.group(2)}'
        result = "\n".join(trial)
        try:
            if tomllib.loads(result) == expected:
                return result
        except tomllib.TOMLDecodeError:
            continue
    raise ValueError("cannot change just the version and the pin")


def problems_online(text: str, update: Update) -> list[str]:
    """What is wrong with the entry as it would be, found as ``--online`` does.

    :param text: The edited entry.
    :param update: The update it makes.
    """
    import build_index  # pylint: disable=import-outside-toplevel
    from dasha import catalogue  # pylint: disable=import-outside-toplevel

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        (path / f"{update.id}.toml").write_text(text, encoding="utf-8", newline="\n")
        entries, problems = build_index.read_entries(path)
        if problems:
            return problems
        return build_index.check_online(catalogue.parse_entry(entries[update.id]))


def _clean(text: str) -> str:
    """Text safe to print into a workflow's log.

    :param text: Any text.
    """
    return re.sub(r"[^\x20-\x7e]", "?", text)[:300]


def _say(kind: str, text: str, summary: list[str]) -> None:
    """Print a note, as an annotation when run by GitHub Actions.

    :param kind: ``notice`` or ``warning``.
    :param text: What to say.
    :param summary: Lines for the run's summary page, added to.
    """
    text = _clean(text)
    summary.append(f"- {text}")
    print(f"::{kind}::{text}" if os.environ.get("GITHUB_ACTIONS") else text)


def _prepare(path: Path, update: Update, check: bool) -> str:
    """The edited entry, once it has passed what is checked.

    :param path: The entry's file.
    :param update: What to change.
    :param check: Whether to check it online.
    :raises ValueError: If it cannot be edited, or does not pass.
    """
    text = edited(path.read_text(encoding="utf-8"), update)
    if check and (trouble := problems_online(text, update)):
        raise ValueError("; ".join(trouble))
    return text


def _finish(found: list[Update], args: argparse.Namespace, summary: list[str]) -> None:
    """Write the list, and what GitHub Actions is told.

    :param found: The updates.
    :param args: The arguments.
    :param summary: Lines for the run's summary page.
    """
    if args.json:
        args.json.write_text(
            json.dumps([asdict(one) for one in found], indent=2) + "\n",
            encoding="utf-8",
        )
    if (target := os.environ.get("GITHUB_STEP_SUMMARY")) and summary:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("## Pin updates\n\n" + "\n".join(summary) + "\n")
    if (target := os.environ.get("GITHUB_OUTPUT")) is not None:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"found={'true' if found else 'false'}\n")
    if not summary:
        print("nothing is newer")


def main(argv: list[str] | None = None) -> int:  # pylint: disable=too-many-locals
    """Look for updates, and say, write or list them.

    :param argv: The arguments, or ``None`` for those of the command line.
    :returns: The exit status.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    parser.add_argument("--apps", type=Path, default=Path("apps"))
    parser.add_argument("--only", help="look at one application")
    parser.add_argument("--write", action="store_true", help="edit the entries")
    parser.add_argument("--json", type=Path, help="list the updates in this file")
    parser.add_argument("--no-check", action="store_true", help="skip --online")
    parser.add_argument("--limit", type=int, default=10, help="most updates")
    args = parser.parse_args(argv)

    import build_index  # pylint: disable=import-outside-toplevel

    upstream = Upstream(os.environ.get("GITHUB_TOKEN"))
    entries, bad = build_index.read_entries(args.apps)
    summary: list[str] = []
    for problem in bad:
        _say("warning", problem, summary)
    found: list[Update] = []
    for app_id in sorted(entries):
        if args.only and app_id != args.only:
            continue
        update, notes = find_update(entries[app_id], upstream)
        for note in notes:
            _say("warning", note, summary)
        if update is None:
            continue
        path = args.apps / f"{app_id}.toml"
        try:
            text = _prepare(path, update, not args.no_check)
        except ValueError as error:
            _say(
                "warning",
                f"{app_id}: {update.new_version} not proposed: {error}",
                summary,
            )
            continue
        if len(found) >= args.limit:
            _say(
                "notice",
                f"{app_id}: {update.new_version} waits for a later run",
                summary,
            )
            continue
        found.append(update)
        _say(
            "notice", f"{app_id}: {update.old_version} -> {update.new_version}", summary
        )
        if args.write:
            path.write_text(text, encoding="utf-8", newline="\n")
    _finish(found, args, summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
