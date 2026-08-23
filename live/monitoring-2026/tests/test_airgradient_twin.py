from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from airgradient.cli import DEFAULT_EXPORT
from scripts.build_airgradient_observations import (
    INPUT,
    MEASUREMENTS,
    Monitor,
    audit_timestamp_alignment,
    build_payload,
    clear_outputs,
    historic_last_bucket,
    validate_five_minute_resolution,
    write_outputs,
)


MONITORS = [
    Monitor("10", "1", "aaa", "Outdoor", "EPA", "2026-08-10", "proposed"),
    Monitor("20", "2", "bbb", "Outdoor", "Factory", "2026-08-10", "proposed"),
    Monitor("50", "5", "eee", "Indoor", "Factory", "2026-08-10", "installed"),
]


def row(
    epoch: int,
    *,
    location: str = "10",
    serial: str = "aaa",
    raw: float | None = 3.0,
    corrected: float | None = 4.0,
    datapoints: int | None = 5,
    source: str = "airgradient_past",
) -> dict[str, str]:
    return {
        "observed_at_epoch_utc": str(epoch),
        "location_id": location,
        "serial_number": serial,
        "source_code": source,
        "datapoints": "" if datapoints is None else str(datapoints),
        "pm25_raw_ug_m3": "" if raw is None else str(raw),
        "pm25_corrected_ug_m3": "" if corrected is None else str(corrected),
        "temperature_corrected_c": "20.5",
    }


class AirGradientTwinTests(unittest.TestCase):
    def test_collector_default_export_is_the_twin_builder_input(self):
        self.assertEqual(DEFAULT_EXPORT.resolve(), INPUT.resolve())

    def test_excludes_historic_overlap_and_starts_at_first_new_bucket(self):
        payload, _, counts = build_payload(
            [row(1_200), row(1_500)], MONITORS, historic_last=1_200
        )
        self.assertIsNotNone(payload)
        self.assertEqual(payload["start_utc"], "1970-01-01T00:25:00Z")
        self.assertEqual(payload["n"], 1)
        self.assertEqual(counts["historic_overlap"], 1)

    def test_identity_requires_location_and_serial_pair(self):
        payload, _, counts = build_payload(
            [row(1_500, location="10", serial="bbb")], MONITORS, historic_last=None
        )
        self.assertIsNone(payload)
        self.assertEqual(counts["unknown_identity"], 1)

    def test_corrected_is_displayed_but_raw_and_corrected_are_retained(self):
        payload, _, _ = build_payload([row(1_500, raw=7.2, corrected=8.4)], MONITORS, None)
        self.assertEqual(payload["pm25"]["1"], [8.4])
        self.assertEqual(payload["pm25_raw_ug_m3"]["1"], [7.2])
        self.assertEqual(payload["pm25_corrected_ug_m3"]["1"], [8.4])
        self.assertEqual(payload["pm25_display_basis"]["1"], ["corrected"])

    def test_raw_is_used_only_when_corrected_is_missing(self):
        payload, _, _ = build_payload([row(1_500, raw=7.2, corrected=None)], MONITORS, None)
        self.assertEqual(payload["pm25"]["1"], [7.2])
        self.assertEqual(payload["pm25_display_basis"]["1"], ["raw"])

    def test_collector_pm01_header_alias_is_retained_as_pm1(self):
        source = row(1_500)
        source["pm01_raw_ug_m3"] = "1.25"
        source["pm01_corrected_ug_m3"] = "1.5"
        payload, _, _ = build_payload([source], MONITORS, None)
        self.assertEqual(payload["pm1_raw_ug_m3"]["1"], [1.25])
        self.assertEqual(payload["pm1_corrected_ug_m3"]["1"], [1.5])

    def test_gaps_remain_null_and_are_not_interpolated(self):
        payload, _, _ = build_payload([row(1_500), row(2_100)], MONITORS, None)
        self.assertEqual(payload["n"], 3)
        self.assertEqual(payload["pm25"]["1"], [4.0, None, 4.0])
        self.assertEqual(payload["missing_frame_count"], 1)

    def test_latest_age_and_staleness_are_explicit(self):
        payload, _, _ = build_payload(
            [row(1_500)], MONITORS, None, now_epoch=3_000
        )
        self.assertEqual(payload["latest_observation_utc"], "1970-01-01T00:25:00Z")
        self.assertEqual(payload["age_seconds_at_build"], 1_500)
        self.assertTrue(payload["stale_at_build"])

    def test_multiple_raw_observations_are_averaged_inside_one_bucket(self):
        rows = [
            row(1_501, raw=2, corrected=4, datapoints=None, source="airgradient_raw"),
            row(1_560, raw=4, corrected=8, datapoints=None, source="airgradient_raw"),
        ]
        payload, long_rows, _ = build_payload(rows, MONITORS, None)
        self.assertEqual(payload["pm25_raw_ug_m3"]["1"], [3.0])
        self.assertEqual(payload["pm25_corrected_ug_m3"]["1"], [6.0])
        self.assertEqual(payload["coverage_fraction"]["1"], [0.4])
        self.assertEqual(long_rows[0]["quality_code"], "partial")

    def test_scene_outputs_do_not_contain_provider_identity(self):
        payload, long_rows, _ = build_payload([row(1_500)], MONITORS, None)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            out_json = root / "current.json"
            out_csv = root / "current.csv"
            scene = root / "scene.json"
            write_outputs(payload, long_rows, out_json, out_csv, scene)
            encoded = scene.read_text(encoding="utf-8").lower()
            self.assertNotIn("serial_number", encoded)
            self.assertNotIn("aaa", encoded)
            self.assertNotIn("location_id", encoded)
            with out_csv.open("r", encoding="utf-8-sig", newline="") as handle:
                header = next(csv.reader(handle))
            self.assertNotIn("serial_number", header)
            self.assertNotIn("location_id", header)

    def test_clear_outputs_removes_stale_generated_episode(self):
        with tempfile.TemporaryDirectory() as temporary:
            paths = [Path(temporary) / name for name in ("current.json", "current.csv", "scene.json")]
            for path in paths:
                path.write_text("stale", encoding="utf-8")
            removed = clear_outputs(paths)
            self.assertEqual(removed, paths)
            self.assertFalse(any(path.exists() for path in paths))

    def test_hourly_aggregate_rows_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "hourly aggregate"):
            validate_five_minute_resolution(
                [row(1_500, datapoints=60), row(1_800, datapoints=60)]
            )

    def test_timestamp_audit_verifies_left_labelled_api_history(self):
        values = [1, 7, 2, 11, 4, 9, 3, 13]
        with tempfile.TemporaryDirectory() as temporary:
            historic = Path(temporary) / "historic.json"
            historic.write_text(
                json.dumps(
                    {
                        "start_utc": "1970-01-01T00:25:00Z",
                        "step_minutes": 5,
                        "n": len(values),
                        "pm25": {"1": values},
                    }
                ),
                encoding="utf-8",
            )
            rows = [row(1_500 + index * 300, raw=value) for index, value in enumerate(values)]
            audit = audit_timestamp_alignment(rows, MONITORS, historic, minimum_points=5)
        self.assertTrue(audit["verified"])
        self.assertEqual(audit["status"], "verified_left_labelled")

    def test_timestamp_audit_detects_a_five_minute_shift(self):
        values = [1, 7, 2, 11, 4, 9, 3, 13]
        with tempfile.TemporaryDirectory() as temporary:
            historic = Path(temporary) / "historic.json"
            historic.write_text(
                json.dumps(
                    {
                        "start_utc": "1970-01-01T00:25:00Z",
                        "step_minutes": 5,
                        "n": len(values) + 1,
                        "pm25": {"1": values + [5]},
                    }
                ),
                encoding="utf-8",
            )
            rows = [
                row(1_500 + (index + 1) * 300, raw=value)
                for index, value in enumerate(values)
            ]
            audit = audit_timestamp_alignment(rows, MONITORS, historic, minimum_points=5)
        self.assertFalse(audit["verified"])
        self.assertEqual(audit["status"], "shift_detected")
        self.assertEqual(audit["suggested_shift_seconds"], -300)

    def test_timestamp_audit_marks_small_overlap_unverified(self):
        with tempfile.TemporaryDirectory() as temporary:
            historic = Path(temporary) / "historic.json"
            historic.write_text(
                json.dumps(
                    {
                        "start_utc": "1970-01-01T00:25:00Z",
                        "step_minutes": 5,
                        "n": 3,
                        "pm25": {"1": [1, 2, 3]},
                    }
                ),
                encoding="utf-8",
            )
            audit = audit_timestamp_alignment(
                [row(1_500, raw=1), row(1_800, raw=2)],
                MONITORS,
                historic,
                minimum_points=5,
            )
        self.assertFalse(audit["verified"])
        self.assertEqual(audit["status"], "insufficient_overlap")

    def test_historic_last_bucket_uses_left_labelled_frame_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "historic.json"
            path.write_text(
                json.dumps(
                    {"start_utc": "1970-01-01T00:10:00Z", "step_minutes": 5, "n": 3}
                ),
                encoding="utf-8",
            )
            self.assertEqual(historic_last_bucket(path), 1_200)

    def test_every_measurement_array_matches_frame_count(self):
        payload, _, _ = build_payload([row(1_500)], MONITORS, None)
        for name in MEASUREMENTS:
            for values in payload[name].values():
                self.assertEqual(len(values), payload["n"], name)


if __name__ == "__main__":
    unittest.main()
