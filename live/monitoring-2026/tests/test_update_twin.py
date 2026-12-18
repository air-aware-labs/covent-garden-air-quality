from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import update_tempest_twin


class UpdateTwinWorkflowTests(unittest.TestCase):
    def test_offline_rebuild_contacts_neither_provider(self):
        calls: list[tuple[str, ...]] = []
        with patch.object(update_tempest_twin, "run", side_effect=lambda *args, **kwargs: calls.append(args)):
            update_tempest_twin.main(["--offline"])
        self.assertFalse(any(call[:2] == ("-m", "tempest") for call in calls))
        self.assertFalse(any(call[:2] == ("-m", "airgradient") for call in calls))
        self.assertTrue(any(call[-1].endswith("build_airgradient_observations.py") for call in calls))

    def test_configured_default_refreshes_both_collectors(self):
        calls: list[tuple[str, ...]] = []
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / ".airgradient.env"
            config.write_text("configured", encoding="utf-8")
            with patch.object(update_tempest_twin, "AIRGRADIENT_ENV", config), patch.object(
                update_tempest_twin, "run", side_effect=lambda *args, **kwargs: calls.append(args)
            ):
                update_tempest_twin.main([])
        self.assertIn(("-m", "tempest", "sync"), calls)
        self.assertIn(("-m", "tempest", "export"), calls)
        self.assertIn(("-m", "airgradient", "sync"), calls)
        self.assertIn(("-m", "airgradient", "export"), calls)

    def test_initial_days_reaches_both_collectors(self):
        calls: list[tuple[str, ...]] = []
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / ".airgradient.env"
            config.write_text("configured", encoding="utf-8")
            with patch.object(update_tempest_twin, "AIRGRADIENT_ENV", config), patch.object(
                update_tempest_twin, "run", side_effect=lambda *args, **kwargs: calls.append(args)
            ):
                update_tempest_twin.main(["--initial-days", "131"])
        self.assertIn(("-m", "tempest", "sync", "--initial-days", "131"), calls)
        self.assertIn(("-m", "airgradient", "sync", "--initial-days", "131"), calls)

    def test_unconfigured_default_skips_airgradient_api(self):
        calls: list[tuple[str, ...]] = []
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / ".airgradient.env"
            with patch.object(update_tempest_twin, "AIRGRADIENT_ENV", missing), patch.object(
                update_tempest_twin, "run", side_effect=lambda *args, **kwargs: calls.append(args)
            ):
                update_tempest_twin.main([])
        self.assertIn(("-m", "tempest", "sync"), calls)
        self.assertFalse(any(call[:2] == ("-m", "airgradient") for call in calls))


if __name__ == "__main__":
    unittest.main()
