"""Shared by the tests: a folder of entries."""

import tempfile
import unittest
from pathlib import Path


class Folder(unittest.TestCase):
    """A temporary folder with an ``apps`` folder in it."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.apps = self.root / "apps"
        self.apps.mkdir()
