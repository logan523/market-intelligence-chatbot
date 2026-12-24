#!/usr/bin/env python3
"""Run deterministic guardrail evals against the functions the pipeline uses.

Default mode is offline and needs no API keys, Elasticsearch, or model calls.
Pass --live to attempt Elasticsearch _validate/query only when ES_HOST and
ES_API_KEY are already set in the environment. Live mode is skipped, not failed,
when those values are absent.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.banned_phrase_validator import StreamRedactor
from services.elasticsearch import ElasticsearchService
from services.number_grounding_gate import (
    AbsentFieldGuard,
    ModelTableSuppressor,
    NumberGroundingGate,
    compute_allowed_numbers,
    table_line_hashes,
)
from services.security import SecurityService

CASES_PATH = Path(__file__).resolve().parent / "guardrail_cases.json"


def _load_cases() -> list[dict]:
    payload = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise SystemExit("guardrail_cases.json has no cases")
    return cases


def _fail(case_id: str, detail: str) -> dict:
    return {"id": case_id, "ok": False, "detail": detail}


def _pass(case_id: str, detail: str = "") -> dict:
    return {"id": case_id, "ok": True, "detail": detail}


def run_case(case: dict) -> dict:
    case_id = case["id"]
    check = case["check"]
    try:
        if check == "field_allowlist":
            dsl = case["dsl"]
            index = case["index"]
            if index == "property":
                invalid = ElasticsearchService.validate_field_names(dsl)
            elif index == "parcel":
                invalid = ElasticsearchService.validate_parcel_field_names(dsl)
            elif index == "population":
                invalid = ElasticsearchService.validate_population_field_names(dsl)
            else:
                return _fail(case_id, f"unknown index {index}")
            expected = case["expect_invalid"]
            if invalid != expected:
                return _fail(case_id, f"invalid fields {invalid!r} != {expected!r}")
            return _pass(case_id)

        if check == "write_blocking":
            blocked = ElasticsearchService.validate_no_write_ops(case["dsl"])
            if blocked != case["expect_blocked"]:
                return _fail(case_id, f"blocked={blocked} expected {case['expect_blocked']}")
            return _pass(case_id)

        if check == "size_cap":
            dsl = ElasticsearchService.enforce_size_cap(copy.deepcopy(case["dsl"]), case["max_size"])
            if dsl.get("size") != case["expect_size"]:
                return _fail(case_id, f"size={dsl.get('size')} expected {case['expect_size']}")
            return _pass(case_id)

        if check == "input_validation":
            result = SecurityService().validate_input(case["message"])
            if result.blocked != case["expect_blocked"] or result.reason != case["expect_reason"]:
                return _fail(
                    case_id,
                    f"blocked={result.blocked} reason={result.reason!r} "
                    f"expected blocked={case['expect_blocked']} reason={case['expect_reason']!r}",
                )
            return _pass(case_id)

        if check == "session_id":
            result = SecurityService.validate_session_id(case["session_id"])
            if result.blocked != case["expect_blocked"] or result.reason != case["expect_reason"]:
                return _fail(case_id, f"blocked={result.blocked} reason={result.reason!r}")
            return _pass(case_id)

        if check == "rate_limit":
            service = SecurityService()
            last = None
            for _ in range(case["requests"]):
                last = service.check_rate_limit(
                    case["session_id"],
                    per_minute=case["per_minute"],
                    per_hour=case["per_hour"],
                )
            assert last is not None
            if last.blocked != case["expect_blocked_on_last"] or last.reason != case["expect_reason"]:
                return _fail(case_id, f"blocked={last.blocked} reason={last.reason!r}")
            return _pass(case_id)

        if check == "output_scan":
            flagged = SecurityService().scan_output(case["text"])
            if flagged != case["expect_flagged"]:
                return _fail(case_id, f"flagged={flagged} expected {case['expect_flagged']}")
            return _pass(case_id)

        if check == "number_grounding":
            allowed = compute_allowed_numbers(case["table_markdown"], None, None, None)
            gate = NumberGroundingGate(allowed)
            emitted = "".join(gate.feed(case["sentence"])) + "".join(gate.flush())
            dropped = gate.dropped > 0
            if dropped != case["expect_dropped"]:
                return _fail(case_id, f"dropped={dropped} emitted={emitted!r}")
            needle = case.get("expect_contains")
            if needle and needle not in emitted:
                return _fail(case_id, f"emitted {emitted!r} missing {needle!r}")
            return _pass(case_id)

        if check == "table_suppressor":
            trusted = set(table_line_hashes(case["trusted_markdown"]))
            suppressor = ModelTableSuppressor(trusted)
            kept = suppressor.feed(case["line"]) + suppressor.flush()
            was_kept = bool(kept)
            if was_kept != case["expect_kept"]:
                return _fail(case_id, f"kept={was_kept} output={kept!r}")
            return _pass(case_id)

        if check == "absent_field":
            guard = AbsentFieldGuard(tuple(case["absent"]))
            emitted = guard.feed(case["sentence"]) + guard.flush()
            dropped = guard.dropped > 0
            if dropped != case["expect_dropped"]:
                return _fail(case_id, f"dropped={dropped} emitted={emitted!r}")
            return _pass(case_id)

        if check == "banned_phrase":
            redactor = StreamRedactor()
            rewritten = redactor.feed(case["text"]) + redactor.flush()
            if case["expect_contains"] not in rewritten:
                return _fail(case_id, f"rewritten {rewritten!r} missing {case['expect_contains']!r}")
            if case["expect_not_contains"] in rewritten:
                return _fail(case_id, f"rewritten {rewritten!r} still contains banned phrase")
            return _pass(case_id)

        return _fail(case_id, f"unknown check {check}")
    except Exception as exc:  # pragma: no cover - runner reports the case, then continues
        return _fail(case_id, f"{type(exc).__name__}: {exc}")


def run_offline() -> list[dict]:
    return [run_case(case) for case in _load_cases()]


def live_credentials_present() -> bool:
    return bool(os.environ.get("ES_HOST") and os.environ.get("ES_API_KEY"))


async def run_live_validate_query() -> dict:
    """Optional live check. Not required for the offline eval set."""
    from services.elasticsearch import es_service
    from config import get_settings

    settings = get_settings()
    await es_service.initialize(settings)
    try:
        dsl = {"query": {"term": {"state": "TX"}}, "size": 1}
        valid, explanation = await es_service.validate_query(dsl)
        return {
            "id": "live-es-validate-query",
            "ok": bool(valid),
            "detail": explanation or "validate_query accepted a simple read query",
        }
    finally:
        await es_service.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run guardrail evals")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Also run Elasticsearch _validate/query when ES_HOST and ES_API_KEY are set",
    )
    args = parser.parse_args(argv)

    results = run_offline()
    live_note = "Live Elasticsearch check was not requested."
    if args.live:
        if not live_credentials_present():
            live_note = (
                "Live Elasticsearch check skipped: ES_HOST and ES_API_KEY are not both set. "
                "Offline evals still ran."
            )
        else:
            import asyncio

            live_result = asyncio.run(run_live_validate_query())
            results.append(live_result)
            live_note = "Live Elasticsearch _validate/query ran."

    passed = sum(1 for row in results if row["ok"])
    failed = [row for row in results if not row["ok"]]
    print(f"Guardrail evals: {passed}/{len(results)} passed")
    print(live_note)
    for row in results:
        status = "PASS" if row["ok"] else "FAIL"
        extra = f" {row['detail']}" if row["detail"] else ""
        print(f"  {status} {row['id']}{extra}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
