"""Tests of the entries that are published, in ``apps/``."""

import re
import unittest
from pathlib import Path

from dasha import catalogue

import build_index

APPS = Path(__file__).resolve().parent.parent / "apps"


class Published(unittest.TestCase):
    """Every entry that is in the catalogue."""

    def test_they_are_all_read(self) -> None:
        """No entry has a problem, and the first applications are there."""
        entries, problems = build_index.read_entries(APPS)
        self.assertEqual(problems, [])
        self.assertLessEqual({"notepad", "terminal"}, set(entries))

    def test_they_are_pinned(self) -> None:
        """What is installed is a commit, a hash or a release: never a branch."""
        entries, _ = build_index.read_entries(APPS)
        for key, data in entries.items():
            source = catalogue.parse_entry(data).source
            with self.subTest(entry=key):
                if source.kind == "github":
                    self.assertRegex(source.commit, r"[0-9a-f]{40}")
                elif source.kind == "file":
                    self.assertRegex(source.sha256, r"[0-9a-f]{64}")
                else:
                    self.assertTrue(re.fullmatch(r"[A-Za-z0-9._-]+", source.package))

    def test_each_names_what_it_needs(self) -> None:
        """An example application says which Dasha Framework it was made for."""
        for key in ("notepad", "terminal"):
            entry = catalogue.parse_entry(build_index.read_entries(APPS)[0][key])
            with self.subTest(entry=key):
                self.assertEqual(entry.compatibility.min_dasha, "0.0.2")
                self.assertEqual(entry.source.repo, "dashasierra/dasha-framework")
                self.assertEqual(entry.source.subdir, "apps")
