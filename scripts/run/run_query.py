"""
Natural-language questions over the NIFTY 50 knowledge base.

    python scripts/run/run_query.py                                   # interactive
    python scripts/run/run_query.py "Why did TCS's PAT growth slow in FY2024-25?"
    python scripts/run/run_query.py -v "Compare GNPA across the NIFTY 50 banks in FY2024-25"

Needs GEMINI_API_KEY (in .env or the environment).
"""
import os
import sys

import _bootstrap

_bootstrap.setup()

from src import config
from src.common.fiscal import fy_label

SAMPLE_QUESTIONS = [
    "Why did Reliance's PAT change in FY2024-25?",
    "Compare gross NPA and CASA across the NIFTY 50 banks in FY2024-25.",
    "Which companies had exceptional items above 10% of PBT?",
    "How did Tata Steel's borrowings move against the RBI repo rate cycle?",
    "List rating actions and auditor remarks for Bajaj Finance.",
    "How did TCS's revenue growth compare with IT sector peers and the NIFTY 50?",
    "Which trigger years does Sun Pharma have, and why?",
]


def main():
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")):
        sys.exit("Set GEMINI_API_KEY or ANTHROPIC_API_KEY in .env.")
    from src.agents.query_agent import QueryAgent

    verbose = "-v" in sys.argv or "--verbose" in sys.argv
    words = [a for a in sys.argv[1:] if not a.startswith("-")]
    agent = QueryAgent()
    if words:
        print(agent.ask(" ".join(words), verbose=verbose))
        return

    lo, hi = config.DEFAULT_FY_RANGE
    print(f"NIFTY 50 annual-report query agent: {len(config.all_symbols())} companies, "
          f"{fy_label(lo)} to {fy_label(hi)}, ₹ crore (consolidated).\n"
          "Type 'quit' to exit or 'reset' to clear history.\n")
    print("Examples:\n" + "\n".join(f"  - {q}" for q in SAMPLE_QUESTIONS) + "\n")
    while True:
        try:
            q = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if q.lower() in ("quit", "exit", "q"):
            break
        if q.lower() == "reset":
            agent.reset()
            continue
        if q:
            print(f"\nAgent: {agent.ask(q, verbose=verbose)}\n")


if __name__ == "__main__":
    main()
