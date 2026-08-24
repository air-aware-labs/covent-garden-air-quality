from __future__ import annotations

import array
import base64
import json
import math
import unittest
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[2]
TWIN = PROJECT / "digital-twin-v4"


def point_in_polygon(point: tuple[float, float], ring: list[list[float]]) -> bool:
    x, y = point
    inside = False
    previous = ring[-1]
    for current in ring:
        x1, y1 = previous
        x2, y2 = current
        if (y1 > y) != (y2 > y):
            crossing = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < crossing:
                inside = not inside
        previous = current
    return inside


def gable_ring(config: dict) -> list[list[float]]:
    """Plan corners produced by scene.js ``gableRoof``."""
    cx, north = config["centre"]
    yaw = math.radians(config["yaw_deg"])
    corners = []
    for local_x, local_z in (
        (-config["width_m"] / 2, -config["depth_m"] / 2),
        (config["width_m"] / 2, -config["depth_m"] / 2),
        (config["width_m"] / 2, config["depth_m"] / 2),
        (-config["width_m"] / 2, config["depth_m"] / 2),
    ):
        corners.append([
            cx + local_x * math.cos(yaw) + local_z * math.sin(yaw),
            north + local_x * math.sin(yaw) - local_z * math.cos(yaw),
        ])
    return corners


def point_to_line(point, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    return abs(dx * (a[1] - point[1]) - (a[0] - point[0]) * dy) / math.hypot(dx, dy)


def polygons_properly_cross(a: list[list[float]], b: list[list[float]]) -> bool:
    """True for a real edge crossing; shared/collinear party edges are allowed."""
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    for a1, a2 in zip(a, a[1:] + a[:1]):
        for b1, b2 in zip(b, b[1:] + b[:1]):
            o1, o2 = orient(a1, a2, b1), orient(a1, a2, b2)
            o3, o4 = orient(b1, b2, a1), orient(b1, b2, a2)
            if o1 * o2 < -1e-8 and o3 * o4 < -1e-8:
                return True
    return False


class FinalTwinGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.geometry = json.loads(
            (TWIN / "site_geometry.json").read_text(encoding="utf-8")
        )

    def test_colocation_order_height_and_tempest_alignment(self):
        geometry = self.geometry
        deck = geometry["heights"]["garden_deck_m"]
        state = geometry["monitor_states"]["colocation"]
        positions = state["positions"]

        self.assertEqual(state["view_order_right_to_left"], ["1", "2", "3", "4"])
        self.assertEqual(
            sorted((positions[unit]["east_m"], unit) for unit in ("1", "2", "3", "4")),
            [(positions[unit]["east_m"], unit) for unit in ("1", "2", "3", "4")],
        )
        for unit in ("1", "2", "3", "4"):
            self.assertAlmostEqual(positions[unit]["height_m"] - deck, 1.52, places=2)
            self.assertEqual(positions[unit]["mount_base_m"], deck)
            self.assertGreaterEqual(positions[unit]["building_u_m"], 8.04)
            self.assertLessEqual(positions[unit]["building_v_m"], 17.19)

        tempest = geometry["weather_stations"][0]
        self.assertAlmostEqual(tempest["sensor_height_m"] - deck, 1.52, places=2)
        self.assertAlmostEqual(tempest["render_u_m"], positions["1"]["building_u_m"])
        self.assertLess(tempest["render_v_m"], positions["1"]["building_v_m"])
        self.assertEqual(tempest["mount_style"], "universal_wall_mount")
        self.assertAlmostEqual(tempest["mount_anchor_u_m"], 7.79, places=2)
        separation = math.hypot(
            tempest["render_east_m"] - positions["1"]["east_m"],
            tempest["render_north_m"] - positions["1"]["north_m"],
        )
        self.assertGreater(separation, 1.0)

    def test_greenhouse_is_smaller_behind_instruments_and_clear_of_raw_gps(self):
        geometry = self.geometry
        greenhouse = geometry["home"]["greenhouse"]
        self.assertEqual(greenhouse["size_m"], [1.85, 2.6])
        ring = greenhouse["ring"]
        instrument_north = geometry["weather_stations"][0]["render_north_m"]
        self.assertGreater(min(point[1] for point in ring), instrument_north)

        tempest = geometry["weather_stations"][0]
        self.assertFalse(
            point_in_polygon((tempest["east_m"], tempest["north_m"]), ring)
        )

    def test_phantom_instrument_line_plants_and_oversized_meshes_are_gone(self):
        plants = self.geometry["home"]["planting"]
        self.assertEqual(len(plants), 17)
        self.assertTrue(all(plant["at"][1] > -10 for plant in plants))

        scene = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        self.assertIn("new THREE.BoxGeometry(0.22, MONITOR_POD_H, 0.10)", scene)
        self.assertNotIn("new THREE.BoxGeometry(0.7, 0.9, 0.5)", scene)
        self.assertIn("new THREE.CylinderGeometry(0.18, 0.18, 0.055, 28)", scene)
        self.assertNotIn("new THREE.CylinderGeometry(0.37, 0.37, 0.10, 28)", scene)
        self.assertIn("new THREE.TubeGeometry(mountCurve, 24, 0.025, 8, false)", scene)

    def test_installed_layout_matches_photographed_hosts_and_mounts(self):
        states = self.geometry["monitor_states"]
        installed = states["deployment"]["positions"]

        self.assertIn("installed deployment", states["deployment"]["label"])
        self.assertEqual(installed["1"]["mount_style"], "timber_rail")
        self.assertEqual(installed["4"]["mount_style"], "timber_rail")
        # The cross-rail is fixed to the boundary wall, so both pods sit hard
        # against the inner face of the south parapet (the garden deck runs to
        # v = 17.19) and clear of the herb planters, which stop at v = 16.50.
        for unit in ("1", "4"):
            self.assertAlmostEqual(installed[unit]["building_v_m"], 17.05)
            self.assertGreater(installed[unit]["building_v_m"], 16.50)
            self.assertLess(installed[unit]["building_v_m"], 17.19)
        self.assertLess(
            math.hypot(installed["1"]["east_m"] - installed["4"]["east_m"],
                       installed["1"]["north_m"] - installed["4"]["north_m"]),
            2.0,
        )

        self.assertEqual(installed["2"]["mount_style"], "bamboo_screen")
        self.assertIn("81a", installed["2"]["label"])
        homes = {h["key"]: h for h in self.geometry["receptor_homes"]}
        # Unit 2 is clipped to the MIDDLE of the bamboo and stands on its top
        # rail, so both are derived from the screen rather than written out.
        # Pinned to fixed coordinates it stayed at the old west end when the
        # screen was shortened, and ended up buried against the shared house.
        screen = homes["home_81a"]["bamboo_screen"]
        mid = [(screen["from"][i] + screen["to"][i]) / 2 for i in (0, 1)]
        self.assertAlmostEqual(installed["2"]["east_m"], round(mid[0], 2))
        self.assertAlmostEqual(installed["2"]["north_m"], round(mid[1], 2))
        # The screen sits on the ridge of the pitched solar roof, not on a flat belt.
        self.assertAlmostEqual(installed["2"]["mount_base_m"], 8.20)
        unit2 = next(m for m in self.geometry["monitors"] if m["unit"] == "2")
        # On top of the rail, by its own half-height, so the pod clears the canes.
        self.assertAlmostEqual(unit2["height_m"], screen["top_m"] + 0.09)
        self.assertGreater(unit2["height_m"], screen["top_m"])
        along = math.dist(screen["from"], (installed["2"]["east_m"], installed["2"]["north_m"]))
        self.assertAlmostEqual(along, math.dist(screen["from"], screen["to"]) / 2, places=1)

        self.assertEqual(installed["3"]["mount_style"], "metal_balustrade")
        self.assertEqual(installed["3"]["environment"], "outdoor communal balcony")
        self.assertAlmostEqual(installed["3"]["east_m"], -46.14)
        self.assertAlmostEqual(installed["3"]["north_m"], -20.00)
        self.assertEqual(
            {home["key"] for home in self.geometry["receptor_homes"]},
            {
                "intervening_neighbour_76", "home_81a", "neighbour_83",
                "neighbour_85", "neighbour_87",
                "western_private_home", "communal_balcony",
            },
        )
        homes = {home["key"]: home for home in self.geometry["receptor_homes"]}
        self.assertEqual(homes["intervening_neighbour_76"]["osm_id"], "456076840")
        self.assertEqual(homes["home_81a"]["osm_id"], "456076841")
        self.assertEqual(homes["neighbour_83"]["osm_id"], "456076843")
        self.assertEqual(homes["neighbour_85"]["osm_id"], "456076844")
        self.assertEqual(homes["neighbour_87"]["osm_id"], "456076846")
        self.assertIn("interrupts the lower direct view", homes["home_81a"]["screening_note"])
        self.assertEqual(len(homes["home_81a"]["bamboo_screens"]), 1)

        screen = homes["home_81a"]["bamboo_screen"]
        a, b = screen["from"], screen["to"]
        side = lambda p: (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        source173 = next(s for s in self.geometry["sources"] if s["key"] == "existing_173")
        panel = homes["home_81a"]["solar_panels"][0]["centre"]
        ring = homes["home_81a"]["upper_garden_ring"]
        area2 = sum(ring[i][0] * ring[i - 1][1] - ring[i - 1][0] * ring[i][1]
                    for i in range(len(ring)))
        garden = (
            sum((ring[i][0] + ring[i - 1][0]) *
                (ring[i][0] * ring[i - 1][1] - ring[i - 1][0] * ring[i][1])
                for i in range(len(ring))) / (3 * area2),
            sum((ring[i][1] + ring[i - 1][1]) *
                (ring[i][0] * ring[i - 1][1] - ring[i - 1][0] * ring[i][1])
                for i in range(len(ring))) / (3 * area2),
        )
        source_side = side((source173["east_m"], source173["north_m"]))
        self.assertGreater(source_side * side(panel), 0)
        self.assertLess(source_side * side(garden), 0)
        # The solar roof is below the garden deck at both ends of its slope.
        self.assertLessEqual(homes["home_81a"]["solar_roof"]["ridge_m"], homes["home_81a"]["deck_m"])
        self.assertLess(
            homes["home_81a"]["solar_roof"]["eaves_m"],
            homes["home_81a"]["solar_roof"]["ridge_m"],
        )
        self.assertIn("terminate on the 83 wall", homes["home_81a"]["house_relationship_note"])

        balcony = homes["communal_balcony"]
        self.assertEqual(len(balcony["safety_rails"]), 2)
        self.assertIn("no steps", balcony["absence_note"].lower())
        self.assertEqual(homes["western_private_home"]["monitor_units"], [])
        self.assertLess(
            min(point[1] for point in homes["western_private_home"]["suppress_lidar_ring"]),
            -22.0,
        )
        rail_a, rail_b = balcony["metal_balustrade"]["from"], balcony["metal_balustrade"]["to"]
        px, py = installed["3"]["east_m"], installed["3"]["north_m"]
        rail_dx, rail_dy = rail_b[0] - rail_a[0], rail_b[1] - rail_a[1]
        point_to_rail = abs(
            rail_dx * (rail_a[1] - py) - (rail_a[0] - px) * rail_dy
        ) / math.hypot(rail_dx, rail_dy)
        self.assertLess(point_to_rail, 0.03)
        scene = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        self.assertIn("barRail(group, home.metal_balustrade)", scene)
        self.assertIn("glassRail(group, home.glass_balustrade)", scene)
        self.assertIn("home.safety_rails", scene)
        self.assertTrue(all(p["deployment_status"] == "installed" for p in installed.values()))

    def test_roof_settings_sit_on_their_own_plot_grid(self):
        """81a's screen follows the plot, and the communal rail is south of the
        private home rather than on it. Both were corrected on 21 August 2026."""
        homes = {home["key"]: home for home in self.geometry["receptor_homes"]}

        def bearing(a, b):
            return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 180

        # The screen used to run at 49 degrees, about 30 degrees off the plot,
        # which is what made the roof garden look skewed against the house.
        plot = homes["home_81a"]["ring"]
        plot_cross = bearing(plot[1], plot[0])
        screen = homes["home_81a"]["bamboo_screen"]
        self.assertLess(
            abs(bearing(screen["from"], screen["to"]) - plot_cross), 5.0,
            "the bamboo screen must run parallel to the 81a plot frontage",
        )
        # The gardens are L-shaped now, so their edges run on BOTH plot axes.
        # Asserting only the first edge is parallel to the frontage was a test
        # of the old rectangle, and it is the wrap that matters.
        for key in ("home_81a", "neighbour_83"):
            for ring_name in ("upper_garden_ring", "lower_solar_ring"):
                ring = homes[key].get(ring_name)
                if not ring:
                    continue
                for i in range(len(ring)):
                    a, b = ring[i - 1], ring[i]
                    if math.dist(a, b) < 0.35:
                        continue          # the party-line stub between the two Ls
                    off = abs(bearing(a, b) - plot_cross) % 90.0
                    self.assertLess(
                        min(off, 90.0 - off), 5.0,
                        f"{key} {ring_name} edge {i} is off both plot axes",
                    )

        # There is exactly one communal gallery and it faces east, clear of the
        # private roof garden opposite. Two rails facing each other across the
        # roof was the error corrected on 21 August.
        balcony_keys = [
            key for key, home in homes.items()
            if home.get("metal_balustrade") or home.get("balcony_ring")
        ]
        self.assertEqual(balcony_keys, ["communal_balcony"])
        rail = homes["communal_balcony"]["metal_balustrade"]
        self.assertAlmostEqual(homes["communal_balcony"]["facing_bearing_deg"], 86.15)
        # The rail runs north-south, so it looks east: its bearing is within a few
        # degrees of the block's cross axis, not along it.
        rail_run = bearing(rail["from"], rail["to"])
        self.assertGreater(
            min(abs(rail_run - 86.15), abs(rail_run - 86.15 + 180)), 80.0,
            "the gallery rail must run north-south so that it faces east",
        )
        # The whole rail is south of, and west of, the whole private roof garden.
        terrace = homes["western_private_home"]["terrace_ring"]
        self.assertLess(
            max(rail["from"][1], rail["to"][1]), min(point[1] for point in terrace),
            "the communal gallery must be south of the private roof garden",
        )
        self.assertLess(
            max(rail["from"][0], rail["to"][0]), min(point[0] for point in terrace),
            "the communal gallery must be west of the private roof garden",
        )
        # It is also clear of it: the two must not read as one structure.
        gap = min(
            math.hypot(rx - tx, ry - ty)
            for rx, ry in (rail["from"], rail["to"])
            for tx, ty in terrace
        )
        self.assertGreater(gap, 1.5, "gallery and roof garden are too close to separate")
        # Only the private garden is planted; the gallery is not a second garden.
        scene_src = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        gallery = scene_src.split('home.key === "communal_balcony"')[1].split("      }")[0]
        self.assertLessEqual(gallery.count("planter(group"), 1)

        # 81a's panels are fixed flush to a pitched roof, so the roof carries
        # the angle: no propped frame, and the screen stands on the ridge.
        roof = homes["home_81a"]["solar_roof"]
        pitch = math.degrees(math.atan2(roof["ridge_m"] - roof["eaves_m"], roof["run_m"]))
        self.assertGreater(pitch, 20.0)
        self.assertLess(pitch, 45.0)
        self.assertTrue(all(p.get("flush") for p in homes["home_81a"]["solar_panels"]))
        self.assertAlmostEqual(
            homes["home_81a"]["bamboo_screen"]["base_m"], roof["ridge_m"]
        )
        # The roof must not project past 81a's own rear wall - it was 2.8 m proud
        # of the row's rear building line before Will's 21 August mark-up.
        rear = homes["home_81a"]["upper_volumes"][0]["ring"]
        rear_se, ref = rear[2], rear[2]
        v = (math.sin(math.radians(171)), math.cos(math.radians(171)))
        overhang = max(
            (p[0] - ref[0]) * v[0] + (p[1] - ref[1]) * v[1]
            for p in homes["home_81a"]["lower_solar_ring"]
        )
        self.assertLess(overhang, 0.15, "81a's solar roof projects past the rear building line")

        # Real 81 and 83 have effectively the same measured ridge envelope. The
        # former authored "81" was actually on plot 85 and encoded a false
        # >1 m height difference; number 83 now uses its real OSM identity.
        buildings = {str(b["osm_id"]): b for b in self.geometry["buildings"]}
        self.assertLess(
            abs(buildings["456076841"]["ridge_m"] - buildings["456076843"]["ridge_m"]),
            0.20,
        )
        neighbour = homes["neighbour_83"]
        # The shared house is flat topped, not gabled - the surface reads 11.7 m
        # across six metres by two, which is a flat roof behind a parapet. The
        # gable it replaced came from measuring one footprint that held both the
        # house and the garden, so the p20 landed on the garden and the p90 on
        # the house and a tent got fitted between two unrelated things.
        self.assertNotIn("gable", neighbour)
        shared = next(v for v in neighbour["upper_volumes"] if v["top_m"] > 11.0)
        self.assertAlmostEqual(shared["top_m"], 11.55)
        for osm_id in ("456076841", "456076843"):
            self.assertLess(abs(shared["top_m"] - buildings[osm_id]["ridge_m"]), 0.20)
        self.assertIn("nDSM", neighbour["provenance"])

        # The gallery reads as a gallery: a canopy over it, above head height.
        canopy = homes["communal_balcony"]["canopy"]
        self.assertGreater(canopy["base_m"], rail["top_m"])
        self.assertGreater(canopy["base_m"] - homes["communal_balcony"]["deck_m"], 2.0)

    def test_three_flush_panels_fit_the_solar_roof(self):
        home = next(h for h in self.geometry["receptor_homes"] if h["key"] == "home_81a")
        panels = home["solar_panels"]
        roof = home["solar_roof"]
        self.assertEqual(len(panels), 3)
        self.assertTrue(all(panel.get("flush") for panel in panels))
        self.assertIn("Three equal panels", home["solar_panel_note"])

        a, b = roof["ridge_from"], roof["ridge_to"]
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        along_unit = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
        fall_point = home["lower_solar_ring"][-1]
        fall_vector = (fall_point[0] - a[0], fall_point[1] - a[1])
        fall_length = math.hypot(*fall_vector)
        fall_unit = (fall_vector[0] / fall_length, fall_vector[1] / fall_length)
        pitch = math.atan2(roof["ridge_m"] - roof["eaves_m"], roof["run_m"])

        projected = []
        for panel in panels:
            delta = (panel["centre"][0] - a[0], panel["centre"][1] - a[1])
            along = delta[0] * along_unit[0] + delta[1] * along_unit[1]
            down = delta[0] * fall_unit[0] + delta[1] * fall_unit[1]
            half_plan_depth = panel["depth_m"] * math.cos(pitch) / 2
            self.assertGreaterEqual(along - panel["width_m"] / 2, -0.01)
            self.assertLessEqual(along + panel["width_m"] / 2, length + 0.01)
            self.assertGreaterEqual(down - half_plan_depth, -0.01)
            self.assertLessEqual(down + half_plan_depth, roof["run_m"] + 0.01)
            projected.append((along, down))

        spacings = [projected[i + 1][0] - projected[i][0] for i in range(2)]
        self.assertAlmostEqual(spacings[0], spacings[1], places=2)
        self.assertLess(max(p[1] for p in projected) - min(p[1] for p in projected), 0.03)
        self.assertEqual(home["bamboo_screen"]["from"], roof["ridge_from"])
        self.assertEqual(home["bamboo_screen"]["to"], roof["ridge_to"])

    def test_81a_roofs_meet_party_walls_without_overlap_or_lidar_remnants(self):
        homes = {h["key"]: h for h in self.geometry["receptor_homes"]}
        home = homes["home_81a"]
        neighbour = homes["neighbour_83"]
        # 23 August: one house for both plots, sitting in the middle and flat
        # topped, so it is a volume on 83 rather than a gable of its own.
        house = neighbour["upper_volumes"][1]["ring"]
        self.assertGreater(neighbour["upper_volumes"][1]["top_m"], 11.0)
        self.assertNotIn("gable", neighbour)
        solar = home["lower_solar_ring"]
        garden = home["upper_garden_ring"]

        # The solar slope starts on the shared house's east wall, and the garden
        # runs along it, rather than either passing through the house.
        east_wall = (house[0], house[1])
        for point in (solar[0], solar[-1]):
            self.assertLess(point_to_line(point, *east_wall), 0.04)
        on_wall = [pt for pt in garden if point_to_line(pt, *east_wall) < 0.04]
        self.assertGreaterEqual(len(on_wall), 2, "the garden must run along the house wall")
        self.assertFalse(polygons_properly_cross(house, solar))
        self.assertFalse(polygons_properly_cross(house, garden))

        wall_dx = east_wall[1][0] - east_wall[0][0]
        wall_dy = east_wall[1][1] - east_wall[0][1]
        side = lambda p: wall_dx * (p[1] - east_wall[0][1]) - wall_dy * (p[0] - east_wall[0][0])
        house_side = side(house[2])
        # Solar and the main deck stay east of the wall. The remaining garden
        # vertices are the intentional narrow return around its north end.
        for point in solar[1:3]:
            self.assertLess(house_side * side(point), 0.01)

        # The deck is deliberately concave: it returns around the north end of
        # 83 and reaches the next party edge instead of stopping as a rectangle.
        self.assertGreaterEqual(len(garden), 6)
        turns = []
        for p, q, r in zip(garden, garden[1:] + garden[:1], garden[2:] + garden[:2]):
            turns.append((q[0] - p[0]) * (r[1] - q[1]) - (q[1] - p[1]) * (r[0] - q[0]))
        self.assertLess(min(turns), 0)
        self.assertGreater(max(turns), 0)
        # 83's L reaches the far west of the pair; 81a's stops at the party line.
        self.assertLess(min(pt[0] for pt in neighbour["upper_garden_ring"]), -27.5)
        self.assertGreater(min(pt[0] for pt in garden), -23.5)
        # and the two Ls meet behind the house rather than stopping either side
        gap = min(math.dist(p, q) for p in garden for q in neighbour["upper_garden_ring"])
        self.assertLess(gap, 0.5, "the two gardens must meet at the back")

        # Every authored plan vertex is comfortably inside a suppression ring;
        # this catches the nine former 11.6-14.0 m east-edge LiDAR cells.
        support_rings = [volume["ring"] for volume in home["upper_volumes"]]
        for ring in (garden, solar, *support_rings):
            for point in ring:
                self.assertTrue(point_in_polygon(tuple(point), home["suppress_lidar_ring"]))
        for point in house:
            self.assertTrue(point_in_polygon(tuple(point), neighbour["suppress_lidar_ring"]))
        pitch = math.atan2(
            home["solar_roof"]["ridge_m"] - home["solar_roof"]["eaves_m"],
            home["solar_roof"]["run_m"],
        )
        solar_underside_at_eave = home["solar_roof"]["eaves_m"] - 0.08 * math.cos(pitch)
        for volume in home["upper_volumes"]:
            self.assertFalse(volume["roof_cap"])
            self.assertLess(volume["top_m"], solar_underside_at_eave)
        self.assertAlmostEqual(home["garden_skirt_base_m"], home["upper_volumes"][0]["top_m"])

    def test_authored_osm_roofs_are_owned_once_and_east_gable_stays_clear(self):
        homes = {h["key"]: h for h in self.geometry["receptor_homes"]}
        building_ids = {str(b["osm_id"]) for b in self.geometry["buildings"]}
        claimed = []
        for home in homes.values():
            for osm_id in home.get("replaces_osm_ids", []):
                self.assertIn(str(osm_id), building_ids)
                claimed.append(str(osm_id))
        self.assertEqual(len(claimed), len(set(claimed)))
        self.assertIn("456076841", claimed)
        self.assertIn("456076843", claimed)
        self.assertNotIn("456076842", building_ids)

        scene = (TWIN / "scene" / "scene.js").read_text(encoding="utf-8")
        self.assertIn("function receptorReplacesWalls", scene)
        self.assertIn("receptorReplacesWalls(home, b.osm_id)", scene)
        self.assertIn("!!home.replace_osm_walls && receptorOsmIds(home)", scene)
        self.assertIn("if (volume.roof_cap !== false)", scene)
        self.assertNotIn("gableRoof(group, -9.80, -4.25", scene)

        garden = homes["home_81a"]["upper_garden_ring"]
        east_gable = gable_ring(homes["intervening_neighbour_76"]["gable"])
        self.assertGreater(homes["intervening_neighbour_76"]["gable"]["yaw_deg"], 0)
        self.assertFalse(polygons_properly_cross(garden, east_gable))
        self.assertFalse(any(point_in_polygon(tuple(point), garden) for point in east_gable))
        self.assertFalse(any(point_in_polygon(tuple(point), east_gable) for point in garden))

    def test_85_and_87_are_drawn_at_their_measured_plateaus(self):
        """The two blocks that finish the County Street run are not invented.

        Both footprints hold a tall front range AND a low rear addition, which
        is what defeated the automatic roof fit - 87 was rejected outright and
        85 got a tent at RMS 2.94 m. Every level authored in their place is a
        plateau in the Environment Agency 1 m nDSM, so the test that matters is
        that each drawn top still agrees with the cells underneath it.
        """
        field = json.loads(
            (TWIN / "scene" / "lidar_field.json").read_text(encoding="utf-8")
        )
        cols, rows = field["cols"], field["rows"]
        raw = base64.b64decode(field["data"])
        grid = array.array("H")
        grid.frombytes(raw)
        west, north = field["west_offset_m"], field["north_offset_m"]

        def measured(ring: list[list[float]]) -> list[float]:
            values = []
            for r in range(rows):
                n = north - r - 0.5
                for q in range(cols):
                    e = west + q + 0.5
                    if not point_in_polygon((e, n), ring):
                        continue
                    height = grid[r * cols + q] / 100.0 - 0.5
                    if height > 1.8:
                        values.append(height)
            return sorted(values)

        homes = {h["key"]: h for h in self.geometry["receptor_homes"]}
        for key in ("neighbour_85", "neighbour_87"):
            home = homes[key]
            self.assertFalse(home["replace_osm_walls"])
            suppress = home["suppress_lidar_ring"]
            for volume in home["upper_volumes"]:
                with self.subTest(home=key, top=volume["top_m"]):
                    # Nothing is drawn outside its own suppression ring, and the
                    # ring is not allowed to reach past the geometry it protects
                    # - that is what punched a hole south of 83.
                    for point in volume["ring"]:
                        self.assertTrue(point_in_polygon(tuple(point), suppress))
                    heights = measured(volume["ring"])
                    self.assertGreaterEqual(len(heights), 8)
                    median = heights[len(heights) // 2]
                    self.assertLess(abs(median - volume["top_m"]), 1.2)

        # 87 is the taller of the two and its roof is a roof, not a garden: it
        # carries no deck, no planting and no skirt, and it runs up to 84's
        # 12.61 m terrace next door rather than stepping down to 85's level.
        top_87 = max(v["top_m"] for v in homes["neighbour_87"]["upper_volumes"])
        top_85 = max(v["top_m"] for v in homes["neighbour_85"]["upper_volumes"])
        self.assertAlmostEqual(top_87, 12.05)
        self.assertGreater(top_87 - top_85, 2.0)
        self.assertLess(abs(top_87 - homes["western_private_home"]["deck_m"]), 1.0)
        for key in ("neighbour_85", "neighbour_87"):
            self.assertNotIn("upper_garden_ring", homes[key])
            self.assertNotIn("planting", homes[key])

    def test_authored_windows_sit_on_a_wall_and_face_outwards(self):
        """Windows are the thing this scene has got wrong twice.

        Both failures put glass somewhere it could not be - detached and
        floating over the carriageway the first time, at a meaningless scale
        the second. So the check is not that a window looks right but that it
        is ON a wall of its own house and facing OUT of it: step half a metre
        along the pane normal and you must leave the building, step half a
        metre back and you must still be inside it.
        """
        homes = {h["key"]: h for h in self.geometry["receptor_homes"]}
        checked = 0
        for key in ("neighbour_85", "neighbour_87"):
            home = homes[key]
            self.assertTrue(home["rear_windows"])
            for window in home["rear_windows"]:
                east, north = window["centre"]
                yaw = math.radians(window["yaw_deg"])
                # facadeWindow puts the pane on local +Z, so after the yaw it
                # faces (sin yaw, -cos yaw) in (east, north).
                out = (math.sin(yaw), -math.cos(yaw))
                with self.subTest(home=key, centre=window["centre"],
                                  height=window["centre_height_m"]):
                    host = None
                    for volume in home["upper_volumes"]:
                        ring = volume["ring"]
                        behind = (east - out[0] * 0.5, north - out[1] * 0.5)
                        ahead = (east + out[0] * 0.5, north + out[1] * 0.5)
                        if point_in_polygon(behind, ring) and not point_in_polygon(ahead, ring):
                            host = volume
                            break
                    self.assertIsNotNone(host, "window is not on an outward wall")
                    # And it fits between the ground and that volume's own top.
                    head = window["centre_height_m"] + window["height_m"] / 2
                    sill = window["centre_height_m"] - window["height_m"] / 2
                    self.assertLess(head, host["top_m"] - 0.25)
                    self.assertGreater(sill, 0.40)
                    checked += 1
        self.assertEqual(checked, 14)


if __name__ == "__main__":
    unittest.main()
