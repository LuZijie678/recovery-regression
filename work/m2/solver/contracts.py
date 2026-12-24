"""M2 contract constants, schema validation, hashing, and relative-path helpers."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

DEFAULT_BOUNDS: dict[str, int] = {
    "max_sends": 3,
    "max_call_depth": 4,
    "max_paths_per_anchor": 200,
    "smt_timeout_ms": 2000,
}

RUNTIME_STATE_SOURCES = {"AGENT_CAPTURE", "MOCK_FIXTURE"}
SIDES = {"OLD", "NEW"}
VALUE_KINDS = {
    "BOOL",
    "INT",
    "LONG",
    "NULL",
    "NON_NULL_REF",
    "STRING_CONST",
    "RUNTIME_TYPE",
    "UNKNOWN",
}
SYMBOL_ROLES = {"INPUT", "STATE", "FAULT_OUTCOME", "INTERNAL"}
SYMBOL_SORTS = {"BOOL", "BV32", "BV64", "REF_NULLABLE", "TYPE", "FINITE_STRING"}
SOLVER_STATUSES = {"SAT", "UNSAT", "UNKNOWN", "TIMEOUT", "NOT_SOLVED"}
GENERATION_SOURCES = {"JOINT_SMT", "FALLBACK_ENUM"}
NO_CORRESPONDENCE_REASONS = (
    "BOTH_NO_HOOK", "OLD_NO_HOOK", "NEW_NO_HOOK", "INVALID_COORDINATE",
    "ATTEMPT_OUT_OF_BOUNDS", "LOGICAL_MISMATCH", "ATTEMPT_MISMATCH",
    "NO_BOUNDARY", "BOUNDARY_MISMATCH",
)
FAULT_CATEGORIES = {"PROTOCOL_CHALLENGE", "NETWORK_FAULT"}
FAULT_TYPES = {
    "close_connection",
    "withhold_response",
    "reply_status",
    "truncate_response",
}
# AB1: use the same category -> (target, allowed units) rules for files and live runs.
OBSERVED_DIFF_RULES = {
    "RETRY_COUNT": ("server_requests", ("total_sends", "additional_sends")),
    "AUTHENTICATOR_CHOICE": ("authenticator", ("authenticator_sequence",)),
    "EXCEPTION_PROPAGATION": ("client_exception", ("exception_types",)),
    "RESOURCE_RELEASE": ("resource_op", ("resource_actions",)),
    "RETURN_VALUE_DIFF": ("return_value", ("value",)),
    "OBSERVED_EFFECT_DIFF": ("observed_effects", ("effect_count",)),
    "FALLBACK_SLICE_PROBE": ("observable_behavior", ("unpredicted_probe",)),
}
OBSERVED_DIFF_CATEGORIES = set(OBSERVED_DIFF_RULES)
VERIFICATION_FAILURE_REASONS = {
    "INJECTION_NOT_ACTIVATED",
    "DIRECTION_MISMATCH",
    "MODEL_MISMATCH",
    "INSUFFICIENT_OBSERVATION",
    "PATH_NOT_REACHED",
    "ENV_ERROR",
    "NO_EXECUTABLE_FAULT_PLAN",
}

REPO_ROOT = Path(__file__).resolve().parents[3]


def repo_relative_path(path: Path | str, base: Path | None = None) -> str:
    """Return a POSIX relative path against base (default: repo root) without leaking local roots."""
    root = (base or REPO_ROOT).resolve()
    p = Path(path)
    if not p.is_absolute():
        return p.as_posix()
    try:
        return p.resolve().relative_to(root).as_posix()
    except ValueError:
        return p.name


def load_json_auto(path: Path | str) -> dict[str, Any]:
    """Load plain UTF-8 JSON or .json.gz."""
    p = Path(path)
    if p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(p.read_text(encoding="utf-8"))


def dump_json(path: Path | str, payload: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_json(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def normalize_bounds(overrides: dict[str, Any] | None = None) -> dict[str, int]:
    bounds = dict(DEFAULT_BOUNDS)
    if overrides:
        for key in DEFAULT_BOUNDS:
            if key in overrides and overrides[key] is not None:
                bounds[key] = int(overrides[key])
    return bounds


def validate_runtime_states(doc: dict[str, Any]) -> list[str]:
    """Validate a runtime_states.json payload against M2-CONTRACT.md §1."""
    errors: list[str] = []
    if doc.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if doc.get("source") not in RUNTIME_STATE_SOURCES:
        errors.append(f"source must be one of {sorted(RUNTIME_STATE_SOURCES)}")
    for ver_key in ("old_version", "new_version"):
        ver = doc.get(ver_key)
        if not isinstance(ver, dict):
            errors.append(f"{ver_key} must be an object")
    if not isinstance(doc.get("seed_test_id"), str) or not doc["seed_test_id"]:
        errors.append("seed_test_id must be a non-empty string")
    states = doc.get("states")
    if not isinstance(states, list):
        errors.append("states must be a list")
    else:
        for idx, rec in enumerate(states):
            if not isinstance(rec, dict):
                errors.append(f"states[{idx}] must be an object")
                continue
            if rec.get("side") not in SIDES:
                errors.append(f"states[{idx}].side must be OLD or NEW")
            for k in ("logical", "stage"):
                if not isinstance(rec.get(k), str) or not rec[k]:
                    errors.append(f"states[{idx}].{k} must be a non-empty string")
            if type(rec.get("attempt")) is not int or rec["attempt"] < 0:
                errors.append(f"states[{idx}].attempt must be a non-negative int")
            loc = rec.get("capture_location")
            if not isinstance(loc, dict):
                errors.append(f"states[{idx}].capture_location must be an object")
            elif doc.get("source") == "AGENT_CAPTURE" and not all(
                    isinstance(loc.get(k), str) and loc[k] for k in ("class_name", "method_name", "descriptor")):
                errors.append(f"states[{idx}].capture_location must include class, method and descriptor")
            bindings = rec.get("bindings")
            if not isinstance(bindings, list):
                errors.append(f"states[{idx}].bindings must be a list")
            else:
                for b_idx, b in enumerate(bindings):
                    if b.get("value_kind") not in VALUE_KINDS:
                        errors.append(
                            f"states[{idx}].bindings[{b_idx}].value_kind invalid: {b.get('value_kind')}"
                        )
    if not isinstance(doc.get("diagnostics"), list):
        errors.append("diagnostics must be a list")
    return errors


def validate_path_summaries(doc: dict[str, Any]) -> list[str]:
    """Validate a path_summaries.json payload against M2-CONTRACT.md §2."""
    errors: list[str] = []
    if doc.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    sides = doc.get("sides")
    if not isinstance(sides, dict):
        errors.append("sides must be an object with old and new")
    else:
        for side_key in ("old", "new"):
            side_obj = sides.get(side_key)
            if not isinstance(side_obj, dict) or not isinstance(side_obj.get("anchors"), list):
                errors.append(f"sides.{side_key}.anchors must be a list")
    if not isinstance(doc.get("diagnostics"), list):
        errors.append("diagnostics must be a list")
    return errors


def valid_request_coordinate(point: Any) -> bool:
    """An executable injection needs an explicit request and a one-based attempt."""
    return (
        isinstance(point, dict)
        and isinstance(point.get("logical"), str) and bool(point["logical"].strip())
        and type(point.get("attempt")) is int and point["attempt"] >= 1
    )


def validate_observed_difference(goal: dict[str, Any]) -> list[str]:
    """Validate the prediction even for direct Harness calls without a goals document."""
    od = goal.get("observed_difference")
    if not isinstance(od, dict):
        return ["observed_difference must be an object"]
    category = od.get("category")
    if not isinstance(category, str) or category not in OBSERVED_DIFF_RULES:
        return [f"observed_difference.category invalid: {category!r}"]
    target, units = OBSERVED_DIFF_RULES[category]
    errors = []
    if od.get("target") != target:
        errors.append(f"observed_difference.target must be {target!r} for {category}")
    if od.get("unit") not in units:
        errors.append(f"observed_difference.unit must be one of {units} for {category}")

    # Omission inherits the injection coordinate. Explicit nulls and conflicts do not.
    point = goal.get("injection_point")
    if "logical" in od:
        logical = od["logical"]
        if not isinstance(logical, str) or not logical.strip():
            errors.append("observed_difference.logical must be a non-empty string")
        elif isinstance(point, dict) and logical != point.get("logical"):
            errors.append("observed_difference.logical conflicts with injection_point.logical")

    for key in ("old_value", "new_value"):
        if key not in od:
            errors.append(f"observed_difference.{key} missing")
            continue
        value = od[key]
        if category in ("RETRY_COUNT", "OBSERVED_EFFECT_DIFF"):
            if type(value) is not int or value < 0:
                errors.append(f"observed_difference.{key} must be a non-negative integer")
        elif category in ("AUTHENTICATOR_CHOICE", "EXCEPTION_PROPAGATION", "RESOURCE_RELEASE"):
            if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
                errors.append(f"observed_difference.{key} must be a list of non-empty strings")
        elif category == "FALLBACK_SLICE_PROBE" and value is not None:
            errors.append(f"observed_difference.{key} must be null for a fallback probe")

    source = goal.get("generation_source")
    if source is not None and (source == "FALLBACK_ENUM") != (category == "FALLBACK_SLICE_PROBE"):
        errors.append("observed_difference.category conflicts with generation_source")
    unaligned = goal.get("no_correspondence", False)
    fallback = category == "FALLBACK_SLICE_PROBE"
    if type(unaligned) is not bool:
        errors.append("no_correspondence must be boolean")
    elif unaligned and (fallback or point is not None or goal.get("fault_plan") is not None):
        errors.append("no_correspondence requires JOINT_SMT without a point or plan")
    # Archived v1 goals may not have a reason. Never attach one to a solved pair or probe.
    if "no_correspondence_reason" in goal and (
        not unaligned or goal["no_correspondence_reason"] not in NO_CORRESPONDENCE_REASONS
    ):
        errors.append("invalid no_correspondence_reason")
    # Hand-written replay controls have no solver status. Stored goals must have one.
    if "solver_status" in goal and (goal["solver_status"] == "NOT_SOLVED") != (fallback or unaligned):
        errors.append("solver_status must be NOT_SOLVED exactly for fallback or no_correspondence")
    return errors


def validate_test_goals(doc: dict[str, Any]) -> list[str]:
    """Validate a test_goals.json payload against M2-CONTRACT.md §3."""
    errors: list[str] = []
    if doc.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    for key in ("old_version", "new_version", "bounds", "summary"):
        if not isinstance(doc.get(key), dict):
            errors.append(f"{key} must be an object")
    goals = doc.get("goals")
    if not isinstance(goals, list):
        errors.append("goals must be a list")
    else:
        for idx, g in enumerate(goals):
            if not isinstance(g, dict):
                errors.append(f"goals[{idx}] must be an object")
                continue
            if not g.get("goal_id"):
                errors.append(f"goals[{idx}].goal_id missing")
            if g.get("solver_status") not in SOLVER_STATUSES:
                errors.append(f"goals[{idx}].solver_status invalid: {g.get('solver_status')}")
            if g.get("generation_source") not in GENERATION_SOURCES:
                errors.append(
                    f"goals[{idx}].generation_source invalid: {g.get('generation_source')}"
                )
            if g.get("fault_category") is not None and g.get("fault_category") not in FAULT_CATEGORIES:
                errors.append(
                    f"goals[{idx}].fault_category invalid: {g.get('fault_category')}"
                )
            errors.extend(f"goals[{idx}].{e}" for e in validate_observed_difference(g))
            point = g.get("injection_point")
            if (point is not None or g.get("fault_plan") is not None) and not valid_request_coordinate(point):
                errors.append(f"goals[{idx}].injection_point requires logical and a positive attempt")
            verif = g.get("verification")
            if verif is not None:
                if not isinstance(verif, dict):
                    errors.append(f"goals[{idx}].verification must be an object")
                else:
                    fr = verif.get("failure_reason")
                    if fr is not None and fr not in VERIFICATION_FAILURE_REASONS:
                        errors.append(
                            f"goals[{idx}].verification.failure_reason invalid: {fr}"
                        )
    if not isinstance(doc.get("diagnostics"), list):
        errors.append("diagnostics must be a list")
    return errors
