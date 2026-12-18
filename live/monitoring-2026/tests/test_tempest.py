from __future__ import annotations

import csv
import os
import tempfile
import unittest
import urllib.error
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tempest.api import ApiError, AuthenticationError, TempestAPI
from tempest import cli
from tempest.cli import MAX_API_RANGE_SECONDS, parse_boundary, time_chunks
from tempest.config import Config, ConfigError, write_config
from tempest.export import CSV_HEADERS, export_csv
from tempest.observations import ObservationError, parse_device_payload, parse_obs_st_row
from tempest.storage import ObservationStore


def sample_row(epoch: int = 1_700_000_000):
    return [
        epoch,
        0.4,
        1.2,
        2.1,
        225,
        3,
        1008.4,
        18.6,
        72,
        12_345,
        1.2,
        155,
        0.1,
        1,
        12,
        2,
        2.55,
        1,
        3.4,
        0.12,
        3.2,
        1,
    ]


class ObservationParsingTests(unittest.TestCase):
    def test_maps_the_official_22_field_obs_st_layout(self):
        parsed = parse_obs_st_row(sample_row())
        self.assertEqual(parsed["observed_at_utc"], 1_700_000_000)
        self.assertEqual(parsed["air_temperature_c"], 18.6)
        self.assertEqual(parsed["wind_direction_deg"], 225)
        self.assertEqual(parsed["local_day_nearcast_rain_mm"], 3.2)
        self.assertEqual(parsed["precipitation_analysis_type"], 1)

    def test_preserves_future_trailing_fields_in_raw_json(self):
        parsed = parse_obs_st_row(sample_row() + ["future-field"])
        self.assertIn("future-field", parsed["raw_json"])
        self.assertEqual(parsed["precipitation_analysis_type"], 1)

    def test_pads_older_18_field_rows(self):
        parsed = parse_obs_st_row(sample_row()[:18])
        self.assertIsNone(parsed["local_day_rain_mm"])
        self.assertIsNone(parsed["precipitation_analysis_type"])

    def test_rejects_wrong_device_observation_type(self):
        with self.assertRaises(ObservationError):
            parse_device_payload({"type": "obs_sky", "obs": [sample_row()]})

    def test_window_without_observations_is_empty_not_an_error(self):
        self.assertEqual(parse_device_payload({"type": "obs_st", "obs": None}), [])

    def test_accepts_null_sensor_values(self):
        row = sample_row()
        row[4] = None
        row[19] = None
        parsed = parse_device_payload({"type": "obs_st", "obs": [row]})[0]
        self.assertIsNone(parsed["wind_direction_deg"])
        self.assertIsNone(parsed["nearcast_rain_interval_mm"])

    def test_rejects_non_numeric_and_non_finite_sensor_values(self):
        for invalid in ("18.6", float("inf"), float("nan"), True):
            row = sample_row()
            row[7] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ObservationError):
                parse_obs_st_row(row)


class WindowTests(unittest.TestCase):
    def test_history_chunks_never_exceed_the_documented_five_days(self):
        end = MAX_API_RANGE_SECONDS * 2 + 500
        chunks = list(time_chunks(0, end))
        self.assertEqual(chunks[0][0], 0)
        self.assertEqual(chunks[-1][1], end)
        for index, (start, stop) in enumerate(chunks):
            self.assertLessEqual(stop - start, MAX_API_RANGE_SECONDS)
            if index:
                self.assertEqual(start, chunks[index - 1][1] + 1)

    def test_date_end_boundary_includes_the_whole_utc_day(self):
        start = parse_boundary("2026-08-12")
        end = parse_boundary("2026-08-12", end_of_date=True)
        self.assertEqual(end - start, 86_399)


class StorageTests(unittest.TestCase):
    def test_upsert_is_idempotent_and_applies_provider_corrections(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "tempest.sqlite3"
            original = parse_obs_st_row(sample_row())
            with ObservationStore(path) as store:
                first = store.upsert_observations(42, [original], collected_at=100)
                second = store.upsert_observations(42, [original], collected_at=200)
                corrected_row = sample_row()
                corrected_row[19] = 0.44
                corrected = parse_obs_st_row(corrected_row)
                third = store.upsert_observations(42, [corrected], collected_at=300)
                stored = list(store.iter_observations(device_id=42))

            self.assertEqual((first.inserted, first.updated), (1, 0))
            self.assertEqual((second.unchanged, second.inserted), (1, 0))
            self.assertEqual((third.inserted, third.updated), (0, 1))
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0]["nearcast_rain_interval_mm"], 0.44)
            self.assertEqual(stored[0]["first_collected_at_utc"], 100)
            self.assertEqual(stored[0]["last_collected_at_utc"], 300)

            with ObservationStore(path) as store:
                fourth = store.upsert_observations(42, [corrected], collected_at=400)
                refreshed = list(store.iter_observations(device_id=42))[0]
            self.assertEqual(fourth.unchanged, 1)
            self.assertEqual(refreshed["last_collected_at_utc"], 400)

    def test_reconciliation_state_round_trips(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "tempest.sqlite3"
            with ObservationStore(path) as store:
                self.assertIsNone(store.last_reconcile_epoch(42))
                store.mark_reconciled(42, 1_700_000_000)
                self.assertEqual(store.last_reconcile_epoch(42), 1_700_000_000)

    def test_csv_has_explicit_units_utc_and_no_raw_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "tempest.sqlite3"
            csv_path = Path(temporary) / "observations.csv"
            with ObservationStore(db_path) as store:
                store.upsert_observations(42, [parse_obs_st_row(sample_row())])
                count = export_csv(store.iter_observations(device_id=42), csv_path)

            with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(count, 1)
            self.assertEqual(tuple(rows[0]), CSV_HEADERS)
            self.assertEqual(rows[1][0], "2023-11-14T22:13:20Z")
            self.assertIn("station_pressure_hpa", rows[0])
            self.assertNotIn("raw_json", rows[0])


class SyncIntegrationTests(unittest.TestCase):
    def test_empty_database_fetches_one_complete_five_day_window(self):
        requested_windows = []
        now = 1_700_000_000

        class FakeAPI:
            def __init__(self, token):
                self.token = token

            def device_observations(self, device_id, time_start=None, time_end=None):
                requested_windows.append((time_start, time_end))
                return {
                    "status": {"status_code": 0, "status_message": "SUCCESS"},
                    "device_id": device_id,
                    "type": "obs_st",
                    "obs": [sample_row(now)],
                }

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "tempest.sqlite3"
            environment = {
                "TEMPEST_TOKEN": "test-token",
                "TEMPEST_STATION_ID": "24",
                "TEMPEST_DEVICE_ID": "42",
                "TEMPEST_DB": str(database),
            }
            arguments = Namespace(
                from_time=None,
                to_time=None,
                initial_days=5,
                overlap_minutes=10,
            )
            with patch.dict(os.environ, environment), patch.object(cli, "TempestAPI", FakeAPI), patch.object(
                cli.time, "time", return_value=now
            ), redirect_stdout(StringIO()):
                self.assertEqual(cli.sync(arguments), 0)

            self.assertEqual(len(requested_windows), 1)
            self.assertEqual(requested_windows[0][1] - requested_windows[0][0], 5 * 86_400 - 1)
            with ObservationStore(database) as store:
                self.assertEqual(store.observation_count(42), 1)
                self.assertEqual(store.last_reconcile_epoch(42), now)


class SecretHandlingTests(unittest.TestCase):
    def test_authentication_error_never_contains_token_or_full_url(self):
        token = "secret-token-that-must-not-leak"

        def reject(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

        api = TempestAPI(token, opener=reject, sleeper=lambda delay: None)
        with self.assertRaises(AuthenticationError) as caught:
            api.stations()
        message = str(caught.exception)
        self.assertNotIn(token, message)
        self.assertNotIn("https://", message)

    def test_network_error_never_contains_token_or_request_url(self):
        token = "another-secret-token"

        def fail(request, timeout=None):
            raise urllib.error.URLError(request.full_url)

        api = TempestAPI(token, max_attempts=1, opener=fail, sleeper=lambda delay: None)
        with self.assertRaises(ApiError) as caught:
            api.stations()
        message = str(caught.exception)
        self.assertNotIn(token, message)
        self.assertNotIn("https://", message)

    def test_failed_config_replace_removes_plaintext_temporary_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / ".tempest.env"
            config = Config(token="private-token", station_id=24, device_id=42)
            with patch.object(Path, "replace", side_effect=OSError("locked")):
                with self.assertRaises(OSError):
                    write_config(config, path)
            self.assertEqual(list(Path(temporary).glob(".tempest.env.*.tmp")), [])

    def test_new_token_refuses_a_stale_environment_override(self):
        arguments = Namespace(new_token=True, station_id=None, device_id=None)
        with patch.dict(os.environ, {"TEMPEST_TOKEN": "stale-token"}):
            with self.assertRaises(ConfigError):
                cli.configure(arguments)


class ApiCompatibilityTests(unittest.TestCase):
    def test_station_list_accepts_current_stations_key(self):
        api = TempestAPI("test-token")
        with patch.object(
            api,
            "_get_json",
            return_value={
                "status": {"status_code": 0, "status_message": "SUCCESS"},
                "stations": [{"station_id": 424242, "name": "CG plants"}],
            },
        ):
            self.assertEqual(api.stations()[0]["station_id"], 424242)

    def test_station_list_still_accepts_documented_locations_key(self):
        api = TempestAPI("test-token")
        with patch.object(
            api,
            "_get_json",
            return_value={
                "status": {"status_code": 0, "status_message": "SUCCESS"},
                "locations": [{"station_id": 67, "name": "Legacy response"}],
            },
        ):
            self.assertEqual(api.stations()[0]["station_id"], 67)


if __name__ == "__main__":
    unittest.main()
