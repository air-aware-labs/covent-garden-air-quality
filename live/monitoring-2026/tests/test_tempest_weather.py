from __future__ import annotations

import math
import unittest

from scripts.build_tempest_weather import STEP_SECONDS, aggregate_rows


def weather_row(
    epoch: int,
    *,
    interval_minutes: int = 1,
    speed: float = 1.0,
    direction: float = 0.0,
    rain: float = 0.0,
    nearcast: float | None = None,
    analysis_type: int = 0,
) -> dict[str, object]:
    return {
        "device_id": "42",
        "_epoch": epoch,
        "_duration_s": interval_minutes * 60.0,
        "air_temperature_c": 20.0,
        "relative_humidity_percent": 50.0,
        "station_pressure_hpa": 1012.0,
        "wind_lull_m_s": max(0.0, speed - 0.4),
        "wind_average_m_s": speed,
        "wind_gust_m_s": speed + 0.8,
        "wind_direction_degrees": direction,
        "rain_interval_mm": rain,
        "nearcast_rain_interval_mm": nearcast,
        "precipitation_analysis_type_code": analysis_type,
        "local_day_rain_mm": rain,
        "local_day_nearcast_rain_mm": nearcast,
        "precipitation_type_code": 0,
        "solar_radiation_w_m2": 300.0,
        "uv_index": 3.0,
        "illuminance_lux": 30_000.0,
        "lightning_strike_count": 0,
        "lightning_average_distance_km": 0,
        "battery_v": 2.5,
    }


class TempestFiveMinuteTests(unittest.TestCase):
    def test_five_minute_report_ending_on_boundary_maps_to_previous_bucket(self):
        end = 1_800  # 00:30; represented interval starts at 00:25
        payload = aggregate_rows([weather_row(end, interval_minutes=5)])
        self.assertEqual(payload["start_utc"], "1970-01-01T00:25:00Z")
        self.assertEqual(payload["coverage_fraction"], [1.0])
        self.assertEqual(payload["quality_code"], ["complete"])

    def test_five_one_minute_reports_make_one_complete_bucket(self):
        bucket = 3_000
        rows = [weather_row(bucket + minute * 60, speed=float(minute)) for minute in range(1, 6)]
        payload = aggregate_rows(rows)
        self.assertEqual(payload["n"], 1)
        self.assertEqual(payload["sample_count"], [5])
        self.assertEqual(payload["wind_average_m_s"], [3.0])
        self.assertEqual(payload["wind_lull_m_s"], [0.6])
        self.assertEqual(payload["wind_gust_m_s"], [5.8])

    def test_direction_wraparound_uses_vectors(self):
        bucket = 6_000
        rows = [
            weather_row(bucket + 60, direction=350.0),
            weather_row(bucket + 120, direction=10.0),
        ]
        payload = aggregate_rows(rows)
        direction = payload["wind_from_deg"][0]
        self.assertTrue(direction < 1.0 or direction > 359.0)

    def test_opposing_calm_resultant_has_no_direction(self):
        bucket = 9_000
        rows = [
            weather_row(bucket + 60, speed=1.0, direction=0.0),
            weather_row(bucket + 120, speed=1.0, direction=180.0),
        ]
        payload = aggregate_rows(rows)
        self.assertIsNone(payload["wind_from_deg"][0])

    def test_cadence_transition_keeps_true_gap_partial(self):
        # 15:00 five-minute report covers 14:55-15:00. The next 15:05 report
        # covers only 15:04-15:05, leaving four minutes unrepresented.
        boundary = 54_000
        rows = [
            weather_row(boundary, interval_minutes=5),
            weather_row(boundary + STEP_SECONDS, interval_minutes=1),
        ]
        payload = aggregate_rows(rows)
        self.assertEqual(payload["coverage_fraction"], [1.0, 0.2])
        self.assertEqual(payload["quality_code"], ["complete", "partial"])

    def test_rain_preserves_raw_and_selects_display_nearcast(self):
        row = weather_row(
            60_300,
            interval_minutes=5,
            rain=0.4,
            nearcast=0.7,
            analysis_type=1,
        )
        payload = aggregate_rows([row])
        self.assertEqual(payload["rain_raw_5min_mm"], [0.4])
        self.assertEqual(payload["rain_nearcast_5min_mm"], [0.7])
        self.assertEqual(payload["rain_display_5min_mm"], [0.7])
        self.assertEqual(payload["rain_selection_code"], ["nearcast_display"])

    def test_all_arrays_match_frame_count(self):
        payload = aggregate_rows([weather_row(90_300, interval_minutes=5)])
        for key, value in payload.items():
            if isinstance(value, list):
                self.assertEqual(len(value), payload["n"], key)
        for direction in payload["wind_from_deg"]:
            self.assertTrue(direction is None or 0 <= direction < 360)
        self.assertFalse(any(math.isnan(value) for value in payload["coverage_fraction"]))


if __name__ == "__main__":
    unittest.main()
