from __future__ import annotations

import csv
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from airgradient import cli
from airgradient.api import AirGradientAPI, ApiError, AuthenticationError, NoDataError
from airgradient.cli import (
    MAX_API_RANGE_SECONDS,
    _reject_hourly_history,
    _select_locations,
    _validated_discovery,
    parse_boundary,
    time_chunks,
)
from airgradient.config import Config, ConfigError, parse_location_ids, write_config
from airgradient.export import CSV_HEADERS, export_csv
from airgradient.observations import ObservationError, parse_measure, parse_measures_payload
from airgradient.storage import ObservationStore, StorageError


def timestamp(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def sample_measure(epoch: int = 1_700_000_000, location_id: int = 42):
    return {
        "locationId": location_id,
        "locationName": "Roof",
        "locationType": "outdoor",
        "serialno": "test-serial",
        "model": "O-1PST",
        "timestamp": timestamp(epoch),
        "datapoints": 5,
        "pm01": 4.1,
        "pm02": 5.2,
        "pm10": 6.3,
        "pm01_corrected": 3.9,
        "pm02_corrected": 4.8,
        "pm10_corrected": 5.7,
        "pm003Count": 1234,
        "atmp": 22.4,
        "atmp_corrected": 21.8,
        "rhum": 48,
        "rhum_corrected": 50,
        "rco2": 430,
        "rco2_corrected": 425,
        "tvoc": None,
        "tvocIndex": 22,
        "noxIndex": 3,
        "batteryVoltage": 4.12,
        "panelVoltage": 5.01,
        "wifi": -61,
        "anomalies": [],
    }


class ObservationTests(unittest.TestCase):
    def test_keeps_raw_and_corrected_channels_distinct(self):
        parsed = parse_measure(sample_measure())
        self.assertEqual(parsed["pm25_raw_ug_m3"], 5.2)
        self.assertEqual(parsed["pm25_corrected_ug_m3"], 4.8)
        self.assertEqual(parsed["temperature_raw_c"], 22.4)
        self.assertEqual(parsed["temperature_corrected_c"], 21.8)
        self.assertEqual(parsed["observed_at_utc"], 1_700_000_000)
        self.assertEqual(parsed["anomalies_json"], "[]")

    def test_missing_measurements_remain_null(self):
        row = sample_measure()
        del row["pm02_corrected"]
        row["atmp"] = None
        parsed = parse_measure(row)
        self.assertIsNone(parsed["pm25_corrected_ug_m3"])
        self.assertIsNone(parsed["temperature_raw_c"])

    def test_history_datapoints_accepts_provider_decimal_strings_only(self):
        for value, expected in (("1", 1), (" 5 ", 5), (0, 0), (5, 5), (None, None)):
            row = sample_measure()
            row["datapoints"] = value
            with self.subTest(value=value):
                self.assertEqual(parse_measure(row)["datapoints"], expected)

        for invalid in ("", "5.0", "-1", "+5", "1e1", "five", -1):
            row = sample_measure()
            row["datapoints"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ObservationError):
                parse_measure(row)

    def test_expected_location_can_supply_missing_id_but_rejects_mismatch(self):
        row = sample_measure()
        del row["locationId"]
        self.assertEqual(parse_measure(row, 42)["location_id"], 42)
        with self.assertRaises(ObservationError):
            parse_measure(sample_measure(location_id=43), 42)

    def test_rejects_non_numeric_non_finite_and_boolean_measurements(self):
        for invalid in ("5.2", float("inf"), float("nan"), True):
            row = sample_measure()
            row["pm02"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ObservationError):
                parse_measure(row)

    def test_requires_timezone_and_whole_second_timestamp(self):
        for invalid in ("2026-08-12T12:00:00", "2026-08-12T12:00:00.5Z"):
            row = sample_measure()
            row["timestamp"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ObservationError):
                parse_measure(row)

    def test_payload_must_be_an_array(self):
        with self.assertRaises(ObservationError):
            parse_measures_payload({"measurements": []})


class WindowTests(unittest.TestCase):
    def test_history_chunks_never_exceed_documented_ten_days(self):
        end = MAX_API_RANGE_SECONDS * 2 + 500
        chunks = list(time_chunks(0, end))
        self.assertEqual(chunks[0][0], 0)
        self.assertEqual(chunks[-1][1], end)
        for index, (start, stop) in enumerate(chunks):
            self.assertLessEqual(stop - start, MAX_API_RANGE_SECONDS)
            if index:
                self.assertEqual(start, chunks[index - 1][1] + 1)

    def test_date_end_boundary_includes_whole_utc_day(self):
        start = parse_boundary("2026-08-12")
        end = parse_boundary("2026-08-12", end_of_date=True)
        self.assertEqual(end - start, 86_399)

    def test_datetime_boundary_requires_an_offset(self):
        with self.assertRaises(ConfigError):
            parse_boundary("2026-08-12T12:00:00")


class StorageAndExportTests(unittest.TestCase):
    def test_upsert_is_idempotent_and_applies_provider_corrections(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "airgradient.sqlite3"
            original = parse_measure(sample_measure())
            corrected_row = sample_measure()
            corrected_row["pm02_corrected"] = 4.4
            corrected = parse_measure(corrected_row)
            with ObservationStore(path) as store:
                first = store.upsert_observations(42, [original], collected_at=100)
                second = store.upsert_observations(42, [original], collected_at=200)
                third = store.upsert_observations(42, [corrected], collected_at=300)
                stored = list(store.iter_observations([42]))

            self.assertEqual((first.inserted, first.updated), (1, 0))
            self.assertEqual((second.unchanged, second.inserted), (1, 0))
            self.assertEqual((third.inserted, third.updated), (0, 1))
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0]["pm25_corrected_ug_m3"], 4.4)
            self.assertEqual(stored[0]["first_collected_at_utc"], 100)
            self.assertEqual(stored[0]["last_collected_at_utc"], 300)

    def test_reconcile_state_round_trips(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "airgradient.sqlite3"
            with ObservationStore(path) as store:
                self.assertIsNone(store.last_reconcile_epoch(42))
                store.mark_reconciled(42, 1_700_000_000)
                self.assertEqual(store.last_reconcile_epoch(42), 1_700_000_000)

    def test_changed_sensor_serial_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "airgradient.sqlite3"
            first = parse_measure(sample_measure())
            changed_row = sample_measure(epoch=1_700_000_300)
            changed_row["serialno"] = "replacement-serial"
            changed = parse_measure(changed_row)
            with ObservationStore(path) as store:
                store.save_metadata({"id": 1}, [first])
                with self.assertRaisesRegex(StorageError, "different physical sensor"):
                    store.upsert_observations(42, [changed])

    def test_missing_historical_serial_is_not_invented(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "airgradient.sqlite3"
            current = parse_measure(sample_measure())
            historic_row = sample_measure(epoch=1_699_999_700)
            historic_row.pop("serialno")
            historic = parse_measure(historic_row)
            with ObservationStore(path) as store:
                store.save_metadata({"id": 1}, [current])
                store.upsert_observations(42, [historic])
                stored = list(store.iter_observations([42]))
            self.assertIsNone(stored[0]["serial_number"])

    def test_csv_schema_is_stable_measurement_only_and_null_safe(self):
        expected = (
            "location_id", "observed_at_utc", "observed_epoch", "location_name",
            "location_type", "serial_number", "model", "datapoints",
            "pm01_raw_ug_m3", "pm25_raw_ug_m3", "pm10_raw_ug_m3",
            "pm01_corrected_ug_m3", "pm25_corrected_ug_m3", "pm10_corrected_ug_m3",
            "particle_count_0_3um_per_dl", "temperature_raw_c", "temperature_corrected_c",
            "relative_humidity_raw_pct", "relative_humidity_corrected_pct", "co2_raw_ppm",
            "co2_corrected_ppm", "tvoc_ppb", "tvoc_index", "nox_index", "battery_v",
            "panel_v", "wifi_dbm", "location_latitude_deg", "location_longitude_deg",
            "pressure_hpa", "gps_latitude_deg", "gps_longitude_deg", "gps_altitude_m",
            "speed_m_s", "gps_hdop", "motion_code", "anomalies",
        )
        self.assertEqual(CSV_HEADERS, expected)
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "airgradient.sqlite3"
            csv_path = Path(temporary) / "measurements.csv"
            with ObservationStore(db_path) as store:
                store.upsert_observations(42, [parse_measure(sample_measure())])
                count = export_csv(store.iter_observations([42]), csv_path)
            with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(count, 1)
            self.assertEqual(tuple(rows[0]), expected)
            self.assertEqual(rows[1][0:3], ["42", "2023-11-14T22:13:20Z", "1700000000"])
            self.assertEqual(rows[1][expected.index("tvoc_ppb")], "")
            self.assertNotIn("raw_json", rows[0])
            self.assertNotIn("last_collected_at_utc", rows[0])


class ApiAndSecretTests(unittest.TestCase):
    def test_explicit_offline_location_id_does_not_block_configuration_selection(self):
        current = [parse_measure(sample_measure(location_id=42))]
        selected = _select_locations(current, (42, 99))
        self.assertEqual([row["location_id"] for row in selected], [42])

    def test_place_validation_survives_no_current_measurements(self):
        class NoCurrentAPI:
            def place(self):
                return {"id": 1, "name": "Test"}

            def locations_current(self):
                raise NoDataError("none")

        place, current = _validated_discovery(NoCurrentAPI())
        self.assertEqual(place["id"], 1)
        self.assertEqual(current, [])

    def test_official_query_token_auth_is_used(self):
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def read(self):
                return b'{"id":1,"name":"Test"}'

        def open_request(request, timeout=None):
            captured["url"] = request.full_url
            return Response()

        api = AirGradientAPI("test-token", opener=open_request)
        self.assertEqual(api.place()["id"], 1)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(captured["url"]).query)
        self.assertEqual(query["token"], ["test-token"])
        self.assertNotIn("Authorization", captured)

    def test_http_authentication_error_never_contains_token_or_url(self):
        token = "secret-test-token-that-must-not-leak"

        def reject(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, BytesIO())

        api = AirGradientAPI(token, opener=reject, sleeper=lambda delay: None)
        with self.assertRaises(AuthenticationError) as caught:
            api.place()
        message = str(caught.exception)
        self.assertNotIn(token, message)
        self.assertNotIn("https://", message)

    def test_network_error_never_contains_token_or_request_url(self):
        token = "another-secret-test-token"

        def fail(request, timeout=None):
            raise urllib.error.URLError(request.full_url)

        api = AirGradientAPI(token, max_attempts=1, opener=fail, sleeper=lambda delay: None)
        with self.assertRaises(ApiError) as caught:
            api.locations_current()
        message = str(caught.exception)
        self.assertNotIn(token, message)
        self.assertNotIn("https://", message)

    def test_failed_config_replace_removes_plaintext_temporary_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / ".airgradient.env"
            config = Config(token="private-test-token", location_ids=(42, 43))
            with patch.object(Path, "replace", side_effect=OSError("locked")):
                with self.assertRaises(OSError):
                    write_config(config, path)
            self.assertEqual(list(Path(temporary).glob(".airgradient.env.*.tmp")), [])

    def test_config_parses_unique_positive_location_ids(self):
        self.assertEqual(parse_location_ids("42, 43,42"), (42, 43))
        for invalid in ("", "0", "42,nope"):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                parse_location_ids(invalid)

    def test_new_token_refuses_stale_environment_override(self):
        arguments = Namespace(new_token=True, location_ids=None)
        with patch.dict(os.environ, {"AIRGRADIENT_TOKEN": "stale-test-token"}, clear=True):
            with self.assertRaises(ConfigError):
                cli.configure(arguments)


class SyncIntegrationTests(unittest.TestCase):
    def test_hourly_history_is_rejected(self):
        rows = [
            parse_measure(sample_measure(1_700_000_000 + index * 3600))
            for index in range(6)
        ]
        with self.assertRaisesRegex(ObservationError, "hourly history"):
            _reject_hourly_history(rows, 42)

    def test_one_location_with_no_history_does_not_block_others(self):
        now = 1_700_000_000

        class FakeAPI:
            def __init__(self, token):
                self.token = token

            def place(self):
                return {"id": 1, "name": "Test", "timezoneId": "Europe/London"}

            def locations_current(self):
                return [sample_measure(now, 42)]

            def location_past(self, location_id, from_utc, to_utc):
                if location_id == 99:
                    raise NoDataError("no data")
                return [sample_measure(now, location_id)]

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "airgradient.sqlite3"
            environment = {
                "AIRGRADIENT_TOKEN": "test-token",
                "AIRGRADIENT_LOCATION_IDS": "42,99",
                "AIRGRADIENT_DB": str(database),
            }
            arguments = Namespace(
                from_time=None, to_time=None, initial_days=10, overlap_minutes=15
            )
            with patch.dict(os.environ, environment, clear=True), patch.object(
                cli, "AirGradientAPI", FakeAPI
            ), patch.object(cli.time, "time", return_value=now), redirect_stdout(StringIO()):
                self.assertEqual(cli.sync(arguments), 0)
            with ObservationStore(database) as store:
                self.assertEqual(store.observation_count(42), 1)
                self.assertEqual(store.observation_count(99), 0)

    def test_empty_database_fetches_one_complete_ten_day_window(self):
        requested = []
        now = 1_700_000_000

        class FakeAPI:
            def __init__(self, token):
                self.token = token

            def location_past(self, location_id, from_utc, to_utc):
                requested.append((location_id, from_utc, to_utc))
                return [sample_measure(now, location_id)]

            def place(self):
                return {"id": 1, "name": "Test", "timezoneId": "Europe/London"}

            def locations_current(self):
                return [sample_measure(now, 42)]

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "airgradient.sqlite3"
            environment = {
                "AIRGRADIENT_TOKEN": "test-token",
                "AIRGRADIENT_LOCATION_IDS": "42",
                "AIRGRADIENT_DB": str(database),
            }
            arguments = Namespace(
                from_time=None,
                to_time=None,
                initial_days=10,
                overlap_minutes=15,
            )
            with patch.dict(os.environ, environment, clear=True), patch.object(
                cli, "AirGradientAPI", FakeAPI
            ), patch.object(cli.time, "time", return_value=now), redirect_stdout(StringIO()):
                self.assertEqual(cli.sync(arguments), 0)

            self.assertEqual(len(requested), 1)
            start = datetime.strptime(requested[0][1], "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc
            )
            stop = datetime.strptime(requested[0][2], "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc
            )
            self.assertEqual(int((stop - start).total_seconds()), MAX_API_RANGE_SECONDS)
            with ObservationStore(database) as store:
                self.assertEqual(store.observation_count(42), 1)
                self.assertEqual(store.last_reconcile_epoch(42), now)


if __name__ == "__main__":
    unittest.main()
