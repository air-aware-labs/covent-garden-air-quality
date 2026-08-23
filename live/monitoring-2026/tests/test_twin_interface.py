from __future__ import annotations

import re
import unittest
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[2]
TWIN = PROJECT / "digital-twin-v4"


# The private working copy carries a superseded github-pages/ staging folder and
# a shell.html with prose the public build scrubs. Three tests below assert that
# private content, so they are skipped when the suite runs against the published
# tree - which is what CI does, and the point of CI is the geometry.
PRIVATE_TREE = (TWIN / "github-pages").exists()
private_only = unittest.skipUnless(PRIVATE_TREE, "asserts private-tree-only content")


class TwinInterfaceTests(unittest.TestCase):
    def test_dense_panels_are_collapsed_and_views_use_one_select(self):
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        for panel_id in ("top", "hud", "legend", "evidence", "deck"):
            self.assertRegex(
                shell,
                rf'class="panel collapsible collapsed" id="{panel_id}"',
            )
        self.assertIn('id="view-select"', shell)
        self.assertNotRegex(shell, r'<button data-view=')
        self.assertIn('id="right-tools"', shell)

    def test_keyboard_navigation_survives_the_arrow_pad_removal(self):
        """The on-screen pad went to make room for the wind rose. Drag, scroll
        and the arrow keys still drive the camera, so the keyboard bindings are
        now the only non-pointer route and must not be dropped with it."""
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        scene = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        self.assertNotIn("data-nav=", shell)
        self.assertNotIn('id="nav-pad"', shell)
        self.assertIn("window.__nudgeCamera = nudgeCamera", scene)
        self.assertIn('ArrowLeft: "left"', scene)
        self.assertIn('ArrowRight: "right"', scene)
        self.assertIn('Home: "home"', scene)

    def test_wind_rose_reports_the_frame_and_derives_its_sector(self):
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        for element in ("wind-rose", "rose-needle", "rose-sector", "rose-speed",
                        "rose-dir", "rose-src"):
            self.assertIn(f'id="{element}"', shell)
        # The 173-over-the-terrace sector is read off the monitors' own upwind
        # bearings, so it tracks the geometry instead of a remembered number.
        self.assertIn("upwind_sector_deg", shell)
        self.assertIn("updateRose(weather)", shell)
        # Rotation must stay on the SVG attribute form: a CSS transform-origin
        # applies the centre a second time and throws the needle off the dial.
        self.assertNotIn("transform-origin:50px 50px", shell)
        self.assertIn('"rotate(" + (+direction).toFixed(1) + " 50 50)"', shell)

    def test_pm_chart_selects_an_instrument_and_keeps_the_indoor_caveat(self):
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        for element in ("aq-chart", "aq-plot", "aq-line", "aq-play", "aq-value",
                        "aq-unit-select", "aq-note"):
            self.assertIn(f'id="{element}"', shell)
        # Downsampling must keep maxima. These episodes are short excursions on a
        # low floor, and a mean-per-column would erase exactly the evidence.
        self.assertIn("if (best === null || +v > best) best = +v;", shell)
        self.assertIn("own scale; do not compare directly with outdoor units", shell)
        self.assertIn("Outdoor average", shell)
        self.assertIn("Unit \" + u + \" (indoor)", shell)
        self.assertIn("rebuildAqSeries(true)", shell)
        self.assertIn("updateAqPlayhead()", shell)

    def test_times_on_screen_are_site_local_and_labelled(self):
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        scene = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        self.assertIn('timeZone: "Europe/London"', shell)
        self.assertIn('timeZoneName: "short"', shell)
        self.assertIn("window.__londonParts", scene)
        self.assertIn("Times are local (BST/GMT)", shell)
        self.assertIn('clock.timeZoneName || ""', shell)

    @private_only
    def test_plume_is_on_by_default_but_explicitly_illustrative(self):
        """The plume is the model's main exploratory layer, so it opens on.
        The page must keep the caveat with the animation and let users turn it off."""
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        scene = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        self.assertIn('id="t-plume" checked', shell)
        self.assertIn("not measured emissions", shell)
        self.assertIn("window.__plumeScenarioStrength", shell)
        self.assertIn("Math.max(scheduled, 0.72) : 0", shell)
        self.assertIn("plumePreview: true", scene)
        self.assertIn("? window.__plumeScenarioStrength", scene)

    def test_plume_caption_is_shown_whenever_smoke_is_drawn(self):
        """The full statement lives in the masthead paragraph, which is a closed
        drawer; the chip is what a screenshot of the smoke carries with it."""
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        self.assertIn('id="plume-flag"', shell)
        self.assertIn("It does not show that an outlet was operating.", shell)
        self.assertIn("<strong>Plume display:</strong> on by default", shell)
        self.assertIn('elPlumeFlag.classList.toggle("on", live.length > 0)', shell)

    def test_playback_is_compact_and_does_not_hide_measurements(self):
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        self.assertIn('id="playback"', shell)
        self.assertIn('id="record-select"', shell)
        self.assertIn('id="play"', shell)
        self.assertIn('id="time"', shell)
        self.assertNotIn("body.deck-open #corner{display:none}", shell)
        self.assertIn("Latest roof weather:", shell)

    def test_public_copy_uses_plain_language_and_avoids_false_precision(self):
        shell = (TWIN / "scene" / "shell.html").read_text(encoding="utf-8")
        scene = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        for phrase in (
            "AirGradient API · as of",
            "timestamp-aligned",
            "placement provisional",
            "right to left: 1, 2, 3, 4",
            "others GPS placeholders",
        ):
            self.assertNotIn(phrase, shell)
        self.assertIn("Latest available:", shell)
        self.assertIn("Installed deployment", shell)
        self.assertIn("Units 1 &amp; 4 share the Tempest rail", shell)
        self.assertIn("approximate location", scene)
        self.assertNotIn('s.outlet_m.toFixed(2) + " m outlet"', scene)

    @private_only
    def test_public_build_strips_personal_names_from_embedded_provenance(self):
        builder = (TWIN / "scene" / "build_scene.py").read_text(encoding="utf-8")
        published = (TWIN / "github-pages" / "public-site" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("def public_safe_text", builder)
        for name in ("Will", "Alex", "Grant", "Harbidge"):
            self.assertIsNone(re.search(rf"\b{name}\b", published), name)

    @private_only
    def test_github_pages_workflow_is_safe_and_inert_until_opt_in(self):
        workflow = (
            TWIN / "github-pages" / "refresh-digital-twin.yml.example"
        ).read_text(encoding="utf-8")
        self.assertTrue(workflow.endswith("\n"))
        self.assertIn("secrets.TEMPEST_TOKEN", workflow)
        self.assertIn("secrets.AIRGRADIENT_TOKEN", workflow)
        self.assertIn("PUBLISH_COVENTG_PRECISE_SITE", workflow)
        self.assertIn("I_ACCEPT_PUBLICATION", workflow)
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertFalse((PROJECT / ".github" / "workflows" / "refresh-digital-twin.yml").exists())
        self.assertIsNone(re.search(r"[0-9a-f]{8}-[0-9a-f-]{27,}", workflow, re.I))


if __name__ == "__main__":
    unittest.main()
