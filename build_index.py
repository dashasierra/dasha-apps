"""Builds the catalogue: checks each app's TOML file and writes index.json.

Run ``python build_index.py`` to check and build, and add ``--online`` to also
fetch what each entry points at (the pinned commit, the file's hash, the PyPI
release, and that the release's ``requires_python`` allows the entry's
``min_python``), so that an entry that cannot be installed is found here and not
by the people who try it. The checking of an entry is Dasha Framework's own
(``dasha.catalogue.parse_entry``), so what passes here is what the desktop reads.
"""

import argparse
import ast
import html
import json
import re
import sys
import tempfile
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dasha import archive, catalogue, net

MAX_FILE = 64 * 1024
"""The largest an entry's file may be, in bytes."""

FLOOR = "3.12"
"""The oldest Python that Dasha Framework runs on, so what an entry that gives no
``min_python`` is taken to need."""

_CLAUSE = re.compile(r"(~=|===|==|!=|<=|>=|<|>)\s*([0-9]+(?:\.[0-9]+)*)(\.\*)?")
_REQUIREMENT = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==(.+)")
_IGNORED = frozenset({".gitkeep"})


def read_entries(folder: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Read and check every ``<id>.toml`` in a folder.

    :param folder: The folder of entries.
    :returns: The entries by id, and a problem for each that is not right.
    """
    found: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for path in sorted(folder.iterdir() if folder.is_dir() else []):
        if path.name in _IGNORED:
            continue
        if path.suffix != ".toml" or not path.is_file():
            problems.append(f"{path.name}: only .toml files of entries belong here")
            continue
        try:
            if path.stat().st_size > MAX_FILE:
                raise ValueError(f"larger than {MAX_FILE:,} bytes")
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            entry = catalogue.parse_entry(data, strict=True)
            if entry.id != path.stem:
                raise ValueError(f'the file must be named "{entry.id}.toml"')
        except (OSError, UnicodeDecodeError, ValueError) as error:
            # tomllib.TOMLDecodeError and CatalogueError are both ValueErrors.
            problems.append(f"{path.name}: {error}")
            continue
        found[entry.id] = data
    return found, problems


# Looking at what an entry points at


def _release(text: str) -> tuple[int, ...] | None:
    """The numbers of a version such as ``3.12``, or ``None`` if it is not one.

    :param text: The version.
    """
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", text):
        return None
    return tuple(int(part) for part in text.split("."))


def _padded(
    one: tuple[int, ...], other: tuple[int, ...]
) -> tuple[tuple[int, ...], ...]:
    """Two versions made as long as each other, with zeros.

    :param one: A version.
    :param other: Another.
    """
    size = max(len(one), len(other))
    return one + (0,) * (size - len(one)), other + (0,) * (size - len(other))


def _clause(python: tuple[int, ...], operator: str, wanted: str, star: bool) -> bool:
    """Whether a Python meets one part of a ``requires_python``.

    :param python: The Python's version.
    :param operator: ``>=``, ``==`` and the rest.
    :param wanted: The version it is compared with.
    :param star: Whether that ended in ``.*``.
    :raises ValueError: If it cannot be understood.
    """
    number = _release(wanted)
    if number is None or (star and operator not in ("==", "!=")):
        raise ValueError(wanted)
    have, need = _padded(python, number)
    if star:
        same = have[: len(number)] == number
        return same if operator == "==" else not same
    if operator == "~=":
        if len(number) < 2:
            raise ValueError(wanted)
        return have >= need and have[: len(number) - 1] == number[:-1]
    if operator == "===":
        raise ValueError(wanted)
    return {
        ">=": have >= need,
        ">": have > need,
        "<=": have <= need,
        "<": have < need,
        "==": have == need,
        "!=": have != need,
    }[operator]


def python_meets(python: str, requires: str) -> bool:
    """Whether a Python meets a package's ``requires_python``.

    :param python: The Python's version, such as ``3.12``.
    :param requires: The specifier, such as ``>=3.9,<4``.
    :raises ValueError: If either cannot be understood.
    """
    number = _release(python)
    if number is None:
        raise ValueError(python)
    for part in requires.split(","):
        found = _CLAUSE.fullmatch(part.strip())
        if found is None:
            raise ValueError(part)
        if not _clause(number, found[1], found[2], found[3] is not None):
            return False
    return True


def _python_problem(
    package: str, version: str, data: object, python: str
) -> str | None:
    """Why a release does not support the Python an entry works with, or ``None``.

    :param package: The project.
    :param version: The release.
    :param data: What PyPI said of it.
    :param python: The oldest Python the entry says it works with.
    """
    info = data.get("info") if isinstance(data, Mapping) else None
    requires = info.get("requires_python") if isinstance(info, Mapping) else None
    if not requires:
        return None
    try:
        if python_meets(python, str(requires)):
            return None
    except ValueError:
        return (
            f"{package} {version} says it needs Python {requires}, "
            "which cannot be checked here"
        )
    source = "its min_python" if python != FLOOR else "min_python, or Dasha Framework's"
    return (
        f"{package} {version} needs Python {requires}, but this entry works with "
        f"Python {python} ({source}): raise min_python, or pin a release that "
        "supports it"
    )


def _pypi(package: str, version: str, python: str) -> str | None:
    """Why a PyPI release cannot be installed, or ``None``.

    :param package: The project.
    :param version: The release.
    :param python: The oldest Python the entry says it works with.
    """
    url = f"https://pypi.org/pypi/{package}/{version}/json"
    try:
        data = json.loads(net.fetch(url, limit=2 * 1024 * 1024).body)
    except net.NetError as error:
        return f"{package} {version} is not on PyPI ({error})"
    except ValueError:
        return f"PyPI's answer about {package} {version} was not understood"
    files = data.get("urls", []) if isinstance(data, Mapping) else []
    if not files or all(item.get("yanked") for item in files):
        return f"{package} {version} has no files that can be installed (yanked?)"
    return _python_problem(package, version, data, python)


def _script_problem(path: Path) -> str | None:
    """Why a script is not Python, or ``None``.

    :param path: The script.
    """
    try:
        ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as error:
        return f"{path.name} cannot be read as Python: {error}"
    return None


def _github(entry: catalogue.CatalogueEntry, work: Path) -> str | None:
    """Why a GitHub source cannot be installed, or ``None``.

    :param entry: The entry.
    :param work: A folder to use.
    """
    source = entry.source
    url = f"https://github.com/{source.repo}/archive/{source.commit}.zip"
    try:
        net.download(url, work / "source.zip", sha256=None, limit=50 * 1024 * 1024)
        archive.extract(work / "source.zip", work / "files", subdir=source.subdir)
    except (net.NetError, archive.ArchiveError) as error:
        return f"{source.repo} at {source.commit[:10]}: {error}"
    files = work / "files"
    if entry.run.script:
        script = files / entry.run.script
        return (
            _script_problem(script)
            if script.is_file()
            else f"{entry.run.script} is not in {source.repo} at that commit"
        )
    top = entry.run.module.split(".")[0]
    if not (files / "pyproject.toml").is_file() and not (files / "setup.py").is_file():
        return "it runs a module, so it must be something pip can install"
    roots = (files / top, files / f"{top}.py", files / "src" / top)
    if not any(root.exists() for root in roots):
        return f'the module "{top}" is not in the repository'
    return None


def _file(entry: catalogue.CatalogueEntry, work: Path) -> str | None:
    """Why a file source cannot be installed, or ``None``.

    :param entry: The entry.
    :param work: A folder to use.
    """
    path = work / "script.py"
    try:
        net.download(entry.source.url, path, sha256=entry.source.sha256)
    except net.NetError as error:
        return f"{entry.source.url}: {error}"
    return _script_problem(path)


def check_online(entry: catalogue.CatalogueEntry) -> list[str]:
    """Look at what an entry points at.

    :param entry: The entry.
    :returns: What is wrong, if anything.
    """
    problems: list[str | None] = []
    python = entry.compatibility.min_python or FLOOR
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        if entry.source.kind == "pypi":
            problems.append(_pypi(entry.source.package, entry.version, python))
        elif entry.source.kind == "github":
            problems.append(_github(entry, work))
        else:
            problems.append(_file(entry, work))
        for requirement in entry.requirements:
            if (found := _REQUIREMENT.fullmatch(requirement)) is not None:
                name, pinned = found.groups()
                problems.append(_pypi(name, pinned, python))
    return [problem for problem in problems if problem]


# Writing the site


def _page(entries: list[dict[str, Any]]) -> str:
    """A plain page that lists the applications.

    :param entries: The entries, as in the index.
    """
    rows = "".join(
        "<tr>"
        + "".join(
            f"<td>{html.escape(text)}</td>"
            for text in (
                item["name"],
                item["version"],
                item["summary"],
                ", ".join(item.get("tags", [])),
            )
        )
        + "</tr>\n"
        for item in entries
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dasha applications</title>
</head>
<body>
<h1>Dasha applications</h1>
<p>{len(entries)} applications, for Dasha Desktop's <em>Settings, Applications, Browse</em>
and <code>dasha get-app</code>. The list for programs to read is
<a href="index.json">index.json</a>.</p>
<table>
<tr><th>Name</th><th>Version</th><th>Summary</th><th>Tags</th></tr>
{rows}</table>
</body>
</html>
"""


def write_site(entries: dict[str, dict[str, Any]], out: Path) -> list[str]:
    """Write ``index.json`` and a page, and read the index back as the desktop will.

    :param entries: The checked entries, by id.
    :param out: The folder to write to.
    :returns: Problems found on reading it back.
    """
    ordered = [entries[key] for key in sorted(entries)]
    body = json.dumps(
        {"schema": catalogue.SCHEMA, "apps": ordered},
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
    )
    data = (body + "\n").encode("utf-8")
    try:
        read, left_out = catalogue.read_index(data)
    except catalogue.CatalogueError as error:
        return [f"index.json: {error}"]
    if left_out or len(read) != len(ordered):
        return [f"index.json: {problem}" for problem in left_out] or [
            "index.json: the apps read back are not those written"
        ]
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.json").write_bytes(data)
    (out / "index.html").write_text(_page(ordered), encoding="utf-8", newline="\n")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return []


def main(argv: list[str] | None = None) -> int:
    """Check the entries and build the site.

    :param argv: The arguments, or ``None`` for those of the command line.
    :returns: The exit status.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    parser.add_argument("--apps", type=Path, default=Path("apps"), help="entries")
    parser.add_argument("--out", type=Path, default=Path("site"), help="to write")
    parser.add_argument(
        "--online", action="store_true", help="also fetch what each entry points at"
    )
    args = parser.parse_args(argv)
    entries, problems = read_entries(args.apps)
    if args.online:
        for key, data in entries.items():
            found = catalogue.parse_entry(data)
            problems += [f"{key}.toml: {text}" for text in check_online(found)]
    if len(entries) > catalogue.MAX_ENTRIES:
        problems.append(f"more than {catalogue.MAX_ENTRIES} applications")
    if not problems:
        problems = write_site(entries, args.out)
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"{len(entries)} applications; written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
