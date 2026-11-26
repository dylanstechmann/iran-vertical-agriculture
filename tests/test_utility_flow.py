from __future__ import annotations

import copy
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.generate_model_docs import render_documents
from tools.utility_flow import (
    DEFAULT_FIXTURE,
    FixtureValidationError,
    load_fixture,
    timer_contains,
    validate_fixture,
)


class UtilityFlowFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = load_fixture(DEFAULT_FIXTURE)

    def test_repository_fixture_is_valid(self) -> None:
        validate_fixture(self.data)
        self.assertEqual(self.data["schema_version"], "1.0.0")
        self.assertEqual(len(self.data["scenarios"]), 2)

    def test_duplicate_node_ids_are_rejected(self) -> None:
        self.data["nodes"].append(copy.deepcopy(self.data["nodes"][0]))
        with self.assertRaisesRegex(FixtureValidationError, "duplicate id"):
            validate_fixture(self.data)

    def test_duplicate_flow_ids_are_rejected_across_scenarios(self) -> None:
        self.data["scenarios"][1]["flows"][0]["id"] = self.data["scenarios"][0]["flows"][0]["id"]
        with self.assertRaisesRegex(FixtureValidationError, "flows: duplicate id"):
            validate_fixture(self.data)

    def test_conserved_water_imbalance_is_rejected(self) -> None:
        flow = self.data["scenarios"][0]["flows"][3]
        flow["quantity"]["value"] += 1
        with self.assertRaisesRegex(FixtureValidationError, "water imbalance"):
            validate_fixture(self.data)

    def test_explicitly_unbalanced_information_is_allowed(self) -> None:
        flow = next(
            item
            for item in self.data["scenarios"][0]["flows"]
            if item["medium"] == "information"
        )
        flow["quantity"]["value"] += 5
        validate_fixture(self.data)

    def test_unbalanced_medium_requires_a_reason(self) -> None:
        del self.data["media"]["information"]["unbalanced_reason"]
        with self.assertRaisesRegex(FixtureValidationError, "explicit reason"):
            validate_fixture(self.data)

    def test_invalid_references_are_rejected(self) -> None:
        mutations = (
            ("flow", lambda data: data["scenarios"][0]["flows"][0].update(to_node="missing")),
            ("sensor", lambda data: data["sensors"][0].update(node_id="missing")),
            ("inventory", lambda data: data["inventory_boundaries"]["items"][0].update(container_node_id="missing")),
            ("backup", lambda data: data["backup"].update(node_id="missing")),
        )
        for label, mutate in mutations:
            with self.subTest(reference=label):
                data = copy.deepcopy(self.data)
                mutate(data)
                with self.assertRaisesRegex(FixtureValidationError, "invalid.*reference"):
                    validate_fixture(data)

    def test_nonfinite_and_negative_values_are_rejected(self) -> None:
        for label, bad_value in (("nan", math.nan), ("infinity", math.inf), ("negative", -1)):
            with self.subTest(value=label):
                data = copy.deepcopy(self.data)
                data["scenarios"][0]["flows"][0]["quantity"]["value"] = bad_value
                with self.assertRaisesRegex(FixtureValidationError, "finite|nonnegative"):
                    validate_fixture(data)

    def test_measurement_units_are_mandatory(self) -> None:
        del self.data["lighting"]["lit_area"]["unit"]
        with self.assertRaisesRegex(FixtureValidationError, "nonempty unit"):
            validate_fixture(self.data)

    def test_timer_boundaries_and_duration(self) -> None:
        timer = self.data["timers"][0]
        self.assertFalse(timer_contains(timer, 359.999))
        self.assertTrue(timer_contains(timer, 360))
        self.assertTrue(timer_contains(timer, 1319.999))
        self.assertFalse(timer_contains(timer, 1320))
        timer["expected_daily_on"]["value"] = 961
        with self.assertRaisesRegex(FixtureValidationError, "do not match"):
            validate_fixture(self.data)

    def test_timer_rejects_out_of_day_and_overlapping_intervals(self) -> None:
        with self.subTest(boundary="after day"):
            data = copy.deepcopy(self.data)
            data["timers"][0]["intervals"][0]["end"]["value"] = 1441
            with self.assertRaisesRegex(FixtureValidationError, "0 <= start < end"):
                validate_fixture(data)
        with self.subTest(boundary="overlap"):
            data = copy.deepcopy(self.data)
            first = data["timers"][0]["intervals"][0]
            first["end"]["value"] = 720
            data["timers"][0]["intervals"].append(
                {
                    "start": {"value": 600, "unit": "min_after_midnight"},
                    "end": {"value": 1320, "unit": "min_after_midnight"},
                }
            )
            with self.assertRaisesRegex(FixtureValidationError, "must not overlap"):
                validate_fixture(data)

    def test_unknowns_must_not_gain_assumed_values(self) -> None:
        self.data["unknowns"][0]["value"] = 42
        self.data["unknowns"][0]["unit"] = "kg"
        with self.assertRaisesRegex(FixtureValidationError, "must not contain assumed values"):
            validate_fixture(self.data)

    def test_unknowns_require_evidence_path(self) -> None:
        del self.data["unknowns"][0]["required_evidence"]
        with self.assertRaisesRegex(FixtureValidationError, "required_evidence is required"):
            validate_fixture(self.data)

    def test_lighting_energy_must_match_photoperiod(self) -> None:
        flow = next(
            item
            for item in self.data["scenarios"][0]["flows"]
            if item["to_node"] == "led_lighting"
        )
        flow["quantity"]["value"] += 1
        with self.assertRaisesRegex(FixtureValidationError, "lighting energy|electrical_energy imbalance"):
            validate_fixture(self.data)

    def test_site_identifiers_and_coordinate_fields_are_rejected(self) -> None:
        self.data["coordinates"] = [0, 0]
        with self.assertRaisesRegex(FixtureValidationError, "forbidden field"):
            validate_fixture(self.data)

    def test_generated_documents_are_current(self) -> None:
        for filename, expected in render_documents(self.data).items():
            with self.subTest(document=filename):
                self.assertEqual((ROOT / filename).read_text(encoding="utf-8"), expected)


if __name__ == "__main__":
    unittest.main()
