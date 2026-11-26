#!/usr/bin/env python3
"""Validate the anonymous conceptual utility-flow fixture using only stdlib."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE = ROOT / "fixtures" / "utility_flow_scenarios.v1.json"
SUPPORTED_SCHEMA = "1.0.0"
FORBIDDEN_KEYS = {
    "latitude",
    "longitude",
    "coordinates",
    "site_identifier",
    "actual_site_id",
    "crop_dosing_recipe",
}


class FixtureValidationError(ValueError):
    """Raised when fixture structure or arithmetic is inconsistent."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise FixtureValidationError(message)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _walk_numeric_values(value: Any, path: str = "fixture") -> None:
    """Require finite, nonnegative numbers and units on measurement objects."""
    if isinstance(value, dict):
        for key in value:
            _require(key not in FORBIDDEN_KEYS, f"{path}: forbidden field {key!r}")
        if "value" in value:
            _require(
                isinstance(value.get("unit"), str) and bool(value["unit"].strip()),
                f"{path}: every value must declare a nonempty unit",
            )
            _require(_is_number(value["value"]), f"{path}.value must be numeric")
        for key, child in value.items():
            _walk_numeric_values(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _walk_numeric_values(child, f"{path}[{index}]")
    elif _is_number(value):
        _require(math.isfinite(value), f"{path} must be finite")
        _require(value >= 0, f"{path} must be nonnegative")


def _unique_ids(items: list[dict[str, Any]], label: str) -> set[str]:
    ids: set[str] = set()
    for item in items:
        identifier = item.get("id")
        _require(isinstance(identifier, str) and bool(identifier), f"{label}: missing id")
        _require(identifier not in ids, f"{label}: duplicate id {identifier!r}")
        ids.add(identifier)
    return ids


def timer_contains(timer: dict[str, Any], minute_after_midnight: float) -> bool:
    """Evaluate [start, end) intervals without wrapping or inferring timezones."""
    _require(_is_number(minute_after_midnight), "timer query must be numeric")
    _require(math.isfinite(minute_after_midnight), "timer query must be finite")
    return any(
        interval["start"]["value"] <= minute_after_midnight < interval["end"]["value"]
        for interval in timer["intervals"]
    )


def _validate_timers(data: dict[str, Any], node_ids: set[str]) -> None:
    _unique_ids(data["timers"], "timers")
    for timer in data["timers"]:
        _require(timer["node_id"] in node_ids, f"timer {timer['id']}: invalid node reference")
        _require(
            timer["boundary_convention"] == "start_inclusive_end_exclusive",
            f"timer {timer['id']}: boundary convention must be start-inclusive/end-exclusive",
        )
        day_length = timer["day_length"]
        _require(day_length["unit"] == "min", f"timer {timer['id']}: day length unit must be min")
        _require(day_length["value"] > 0, f"timer {timer['id']}: day length must be positive")
        intervals = timer["intervals"]
        _require(bool(intervals), f"timer {timer['id']}: at least one interval is required")
        total_on = 0.0
        previous_end = 0.0
        for interval in sorted(intervals, key=lambda item: item["start"]["value"]):
            start = interval["start"]
            end = interval["end"]
            _require(
                start["unit"] == "min_after_midnight" and end["unit"] == "min_after_midnight",
                f"timer {timer['id']}: interval units must be min_after_midnight",
            )
            _require(
                0 <= start["value"] < end["value"] <= day_length["value"],
                f"timer {timer['id']}: interval must satisfy 0 <= start < end <= day length",
            )
            _require(
                start["value"] >= previous_end,
                f"timer {timer['id']}: intervals must not overlap",
            )
            total_on += end["value"] - start["value"]
            previous_end = end["value"]
        expected = timer["expected_daily_on"]
        _require(expected["unit"] == "min", f"timer {timer['id']}: expected duration unit must be min")
        _require(
            math.isclose(total_on, expected["value"], rel_tol=0.0, abs_tol=1e-9),
            f"timer {timer['id']}: interval durations do not match expected_daily_on",
        )


def _validate_balances(data: dict[str, Any], nodes: dict[str, dict[str, Any]]) -> None:
    for medium_name, medium in data["media"].items():
        policy = medium["balance_policy"]
        _require(
            policy in {"conserved", "explicitly_unbalanced"},
            f"medium {medium_name}: unsupported balance policy {policy!r}",
        )
        _require(medium["boundary_nodes_exempt"] is True, f"medium {medium_name}: boundary policy must be explicit")
        if policy == "conserved":
            _require(
                _is_number(medium.get("tolerance")) and medium["tolerance"] >= 0,
                f"medium {medium_name}: conserved media need a nonnegative tolerance",
            )
        else:
            _require(
                isinstance(medium.get("unbalanced_reason"), str) and bool(medium["unbalanced_reason"].strip()),
                f"medium {medium_name}: unbalanced media need an explicit reason",
            )

    for scenario in data["scenarios"]:
        flows = scenario["flows"]
        for flow in flows:
            medium = data["media"][flow["medium"]]
            if medium["balance_policy"] != "conserved":
                continue
            source_kind = nodes[flow["from_node"]]["kind"]
            sink_kind = nodes[flow["to_node"]]["kind"]
            _require(source_kind != "sink", f"flow {flow['id']}: conserved flow leaves sink node")
            _require(sink_kind != "source", f"flow {flow['id']}: conserved flow enters source node")

        for node_id, node in nodes.items():
            if node["kind"] != "process":
                continue
            for medium_name, medium in data["media"].items():
                if medium["balance_policy"] != "conserved":
                    continue
                relevant = [flow for flow in flows if flow["medium"] == medium_name and node_id in {flow["from_node"], flow["to_node"]}]
                if not relevant:
                    continue
                incoming = sum(flow["quantity"]["value"] for flow in relevant if flow["to_node"] == node_id)
                outgoing = sum(flow["quantity"]["value"] for flow in relevant if flow["from_node"] == node_id)
                _require(
                    math.isclose(incoming, outgoing, rel_tol=0.0, abs_tol=medium["tolerance"]),
                    f"scenario {scenario['id']}: {medium_name} imbalance at {node_id}: "
                    f"incoming={incoming}, outgoing={outgoing}",
                )


def _validate_lighting(data: dict[str, Any], node_ids: set[str]) -> None:
    lighting = data["lighting"]
    _require(lighting["node_id"] in node_ids, "lighting: invalid node reference")
    timers = {timer["id"]: timer for timer in data["timers"]}
    _require(lighting["timer_id"] in timers, "lighting: invalid timer reference")
    timer = timers[lighting["timer_id"]]
    _require(timer["node_id"] == lighting["node_id"], "lighting and timer node references differ")
    _require(lighting["lit_area"]["unit"] == "m2", "lighting area must use m2")
    _require(
        lighting["average_input_power_density"]["unit"] == "W/m2",
        "lighting power density must use W/m2",
    )
    expected_kwh = (
        lighting["lit_area"]["value"]
        * lighting["average_input_power_density"]["value"]
        / 1000
        * timer["expected_daily_on"]["value"]
        / 60
    )
    for scenario in data["scenarios"]:
        lighting_flows = [
            flow
            for flow in scenario["flows"]
            if flow["medium"] == "electrical_energy" and flow["to_node"] == lighting["node_id"]
        ]
        _require(len(lighting_flows) == 1, f"scenario {scenario['id']}: expected one lighting energy flow")
        _require(
            math.isclose(lighting_flows[0]["quantity"]["value"], expected_kwh, rel_tol=0.0, abs_tol=1e-9),
            f"scenario {scenario['id']}: lighting energy does not match area x power density x photoperiod",
        )


def validate_fixture(data: dict[str, Any]) -> None:
    """Raise FixtureValidationError on the first structural or arithmetic error."""
    _require(isinstance(data, dict), "fixture root must be an object")
    _require(data.get("schema_version") == SUPPORTED_SCHEMA, f"schema_version must be {SUPPORTED_SCHEMA}")
    _require(data.get("status") == "visualization_concept_only", "status must identify visualization-only scope")
    _require(data.get("anonymous_synthetic_assumptions") is True, "assumptions must be explicitly anonymous and synthetic")
    _require(data.get("site_design_validated") is False, "site_design_validated must remain false")
    _require(data.get("certification_claims") == "none", "certification claims are outside fixture scope")
    _walk_numeric_values(data)

    nodes_list = data["nodes"]
    node_ids = _unique_ids(nodes_list, "nodes")
    nodes = {node["id"]: node for node in nodes_list}
    for node in nodes_list:
        _require(node.get("kind") in {"source", "process", "sink"}, f"node {node['id']}: invalid kind")

    media = data["media"]
    scenario_ids = _unique_ids(data["scenarios"], "scenarios")
    _require(bool(scenario_ids), "at least one scenario is required")
    all_flows = [flow for scenario in data["scenarios"] for flow in scenario["flows"]]
    _unique_ids(all_flows, "flows")
    for scenario in data["scenarios"]:
        _require(bool(scenario["flows"]), f"scenario {scenario['id']}: flows must not be empty")
        for flow in scenario["flows"]:
            _require(flow["medium"] in media, f"flow {flow['id']}: unknown medium")
            _require(flow["from_node"] in node_ids, f"flow {flow['id']}: invalid from_node reference")
            _require(flow["to_node"] in node_ids, f"flow {flow['id']}: invalid to_node reference")
            _require(flow["from_node"] != flow["to_node"], f"flow {flow['id']}: self-flows are not supported")
            _require(
                flow["quantity"]["unit"] == media[flow["medium"]]["unit"],
                f"flow {flow['id']}: quantity unit does not match medium",
            )

    _validate_balances(data, nodes)
    _validate_timers(data, node_ids)
    _validate_lighting(data, node_ids)

    inventory = data["inventory_boundaries"]
    _require(isinstance(inventory.get("scope"), str) and bool(inventory["scope"].strip()), "inventory scope is required")
    _unique_ids(inventory["items"], "inventory items")
    for item in inventory["items"]:
        _require(item["container_node_id"] in node_ids, f"inventory {item['id']}: invalid container reference")

    sensor_ids = _unique_ids(data["sensors"], "sensors")
    _require(bool(sensor_ids), "at least one sensor is required")
    for sensor in data["sensors"]:
        _require(sensor["node_id"] in node_ids, f"sensor {sensor['id']}: invalid node reference")
        _require(isinstance(sensor.get("unit"), str) and bool(sensor["unit"]), f"sensor {sensor['id']}: unit required")
        _require(sensor["sample_interval"]["value"] > 0, f"sensor {sensor['id']}: sample interval must be positive")

    unknown_ids = _unique_ids(data["unknowns"], "unknowns")
    _require(bool(unknown_ids), "honest unknowns must be recorded")
    for unknown in data["unknowns"]:
        _require(unknown.get("status") == "unknown", f"unknown {unknown['id']}: status must be unknown")
        _require("value" not in unknown, f"unknown {unknown['id']}: unknowns must not contain assumed values")
        for field in ("reason", "required_evidence"):
            _require(
                isinstance(unknown.get(field), str) and bool(unknown[field].strip()),
                f"unknown {unknown['id']}: {field} is required",
            )

    backup = data["backup"]
    _require(backup["node_id"] in node_ids, "backup: invalid node reference")
    _require(backup["autonomy_unknown_id"] in unknown_ids, "backup: autonomy must reference an explicit unknown")
    for node_id in backup["critical_load_nodes"]:
        _require(node_id in node_ids, f"backup: invalid critical-load node {node_id!r}")

    control = data["local_control"]
    _require(control["controller_node_id"] in node_ids, "local control: invalid controller reference")
    _require(control["dashboard_node_id"] in node_ids, "local control: invalid dashboard reference")
    _require(control["internet_required"] is False, "local control must not require internet")
    _require(control["equipment_outputs"] == "not_modeled", "equipment outputs must remain unmodeled")
    _require(control["data_flow_medium"] in media, "local control: invalid data-flow medium")


def _reject_json_constant(value: str) -> None:
    raise FixtureValidationError(f"non-finite JSON number {value!r} is not allowed")


def load_fixture(path: str | Path = DEFAULT_FIXTURE) -> dict[str, Any]:
    with Path(path).open(encoding="utf-8") as handle:
        data = json.load(handle, parse_constant=_reject_json_constant)
    validate_fixture(data)
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", nargs="?", type=Path, default=DEFAULT_FIXTURE)
    args = parser.parse_args(argv)
    try:
        data = load_fixture(args.fixture)
    except (OSError, json.JSONDecodeError, FixtureValidationError, KeyError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    flow_count = sum(len(scenario["flows"]) for scenario in data["scenarios"])
    print(
        f"OK: schema {data['schema_version']}; {len(data['scenarios'])} scenarios; "
        f"{len(data['nodes'])} nodes; {flow_count} flows; {len(data['unknowns'])} explicit unknowns"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
