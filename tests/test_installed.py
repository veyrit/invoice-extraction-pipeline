"""Regression checks for release-wheel identity and isolated environment ownership."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import build_wheel, verify_installed


class InstalledVerificationTests(unittest.TestCase):
    def test_different_wheel_rejected_before_environment_or_installer(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            name = build_wheel.build_wheel(directory)
            wheel = directory / name
            with wheel.open("ab") as stream:
                stream.write(b"changed artifact")
            env = directory / "installation"
            with patch.object(verify_installed, "fresh_venv") as create, patch.object(verify_installed, "install") as install:
                with self.assertRaisesRegex(ValueError, "differs from this checkout's build"):
                    verify_installed.verify(wheel, env)
                create.assert_not_called()
                install.assert_not_called()
            self.assertFalse(env.exists())

    def test_preserve_existing_environment_and_remove_failed_new_one(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            wheel = directory / build_wheel.build_wheel(directory)
            existing = directory / "existing"
            existing.mkdir()
            marker = existing / "operator.txt"
            marker.write_bytes(b"preserve")
            with patch.object(verify_installed, "install") as install:
                with self.assertRaises(FileExistsError):
                    verify_installed.verify(wheel, existing)
                install.assert_not_called()
            self.assertEqual(marker.read_bytes(), b"preserve")
            new = directory / "fresh"
            with patch.object(verify_installed, "install", side_effect=ValueError("installation interrupted")):
                with self.assertRaisesRegex(ValueError, "installation interrupted"):
                    verify_installed.verify(wheel, new)
            self.assertFalse(new.exists())
