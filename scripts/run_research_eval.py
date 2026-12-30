"""Run the research eval set against Claude and print how each case did.

Without --yes this only lists the cases and the expected cost: nothing is sent.
With --yes each case is one billed Claude call, using LLM_MODEL, LLM_EFFORT and
the credentials from `ant auth login` or ANTHROPIC_API_KEY. The run stops once
--max-cost US dollars (estimated) have been spent.

    uv run python scripts/run_research_eval.py            # dry run
    uv run python scripts/run_research_eval.py --yes      # billed run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import get_settings  # noqa: E402
from app.services.llm import AnthropicLLMClient  # noqa: E402
from evals.research_eval import load_cases, run_eval  # noqa: E402

# Rough per-case cost on Claude Opus 5.6 at medium effort: about 2,000 input
# tokens and up to 3,000 output tokens (thinking included).
ESTIMATED_COST_PER_CASE_USD = 0.07


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--yes", action="store_true", help="make the billed calls")
    parser.add_argument("--max-cost", type=float, default=1.0, help="stop after this many USD")
    parser.add_argument("--case", action="append", help="run only these case ids")
    parser.add_argument("--out", type=Path, help="write full results as JSON here")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.case:
        cases = [case for case in cases if case["id"] in set(args.case)]
    settings = get_settings()
    estimate = ESTIMATED_COST_PER_CASE_USD * len(cases)
    print(f"{len(cases)} cases on {settings.llm_model} (effort {settings.llm_effort}).")
    print(f"Estimated cost about ${estimate:.2f}; the run stops at ${args.max_cost:.2f}.")
    if not args.yes:
        for case in cases:
            print(f"  {case['id']}: {case['about']}")
        print("Dry run: nothing was sent. Add --yes to make the billed calls.")
        return 0

    key = settings.anthropic_api_key
    client = AnthropicLLMClient(
        model=settings.llm_model,
        effort=settings.llm_effort,
        max_tokens=settings.llm_max_tokens,
        api_key=key.get_secret_value() if key else None,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )

    def show(result: dict[str, object]) -> None:
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"{mark} {result['id']} (${result['cost_usd']:.4f}, {result['llm_status']})")
        for item in result["checks"]:  # type: ignore[union-attr]
            if not item["passed"]:
                print(f"     {item['check']}: {item['detail']}")

    try:
        summary = await run_eval(client, cases, max_cost_usd=args.max_cost, on_case=show)
    finally:
        await client.aclose()
    print(f"{summary['passed']}/{summary['total']} passed, estimated ${summary['cost_usd']:.4f}.")
    if args.out:
        args.out.write_text(json.dumps(summary, indent=2, default=str))
        print(f"Results written to {args.out}")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
