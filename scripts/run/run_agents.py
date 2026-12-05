"""
Agent workflow: explain each trigger year with evidence from the filing.

LangGraph nodes: ingestion -> processing -> analysis (peers, NIFTY 50, repo rate)
-> contradiction -> risk -> trigger -> validation -> insight.  Claude is used
when ANTHROPIC_API_KEY is set, otherwise Gemini (GEMINI_API_KEY).

    python scripts/run/run_agents.py --list-triggers           # no LLM calls
    python scripts/run/run_agents.py --company TCS --year 2025 # FY2024-25
    python scripts/run/run_agents.py --company TCS             # every configured year
    python scripts/run/run_agents.py --all-triggers [--skip-done]

Output  data/output/agent_runs/<SYMBOL>_<fy_end>.json (read by the reports and dashboard)
"""
import argparse
import json
import sqlite3
import time

import _bootstrap

_bootstrap.setup()

from src import config
from src.common.fiscal import fy_label
from src.common.units import format_inr

OUT = config.AGENT_OUTPUT_DIR
SUMMARY_KEYS = ("revenue", "net_income", "net_margin_pct", "operating_cash_flow", "net_interest_income",
                "gross_npa_pct", "capital_adequacy_ratio_pct", "gross_written_premium")


def _trigger_rows():
    if not config.DB_PATH.exists():
        raise SystemExit(f"No knowledge base at {config.DB_PATH}. Run run_knowledge_base.py first.")
    conn = sqlite3.connect(config.DB_PATH)
    try:
        return conn.execute("SELECT company, year, trigger_reasons FROM trend_flags "
                            "WHERE is_trigger_year=1 AND data_quality_suspect=0 ORDER BY company, year").fetchall()
    finally:
        conn.close()


def _g(state, key, default=None):
    return state.get(key, default) if isinstance(state, dict) else getattr(state, key, default)


def to_output(symbol: str, year: int, state) -> dict:
    rec = _g(state, "financial_record") or {}
    return {
        "company": symbol, "year": year, "fy_label": fy_label(year),
        "financial_summary": {**{k: rec.get(k) for k in SUMMARY_KEYS if rec.get(k) is not None},
                              "currency": "INR", "unit": "crores", "basis": rec.get("basis", "consolidated")},
        "trigger_reasons": _g(state, "financial_changes", []),
        "trigger_explanations": _g(state, "trigger_explanations", []),
        "contradictions": _g(state, "contradictions", []),
        "risk_flags": _g(state, "risk_flags", []),
        "peer_benchmarks": _g(state, "peer_benchmarks", {}),
        "validation": {"passed": _g(state, "validation_passed", True), "issues": _g(state, "validation_issues", [])},
        "final_summary": _g(state, "final_summary", ""),
        "insight_bullets": _g(state, "insight_bullets", []),
        "report_ready": _g(state, "report_ready", False),
        "pipeline_messages": _g(state, "messages", []),
        "error": _g(state, "error"),
    }


def print_result(r: dict) -> None:
    fs = r.get("financial_summary", {})
    print("-" * 65 + f"\n  {r['company']} — {r['fy_label']}\n" + "-" * 65)
    for k in ("revenue", "net_income", "operating_cash_flow", "net_interest_income"):
        if fs.get(k) is not None:
            print(f"  {k.replace('_', ' '):<22} {format_inr(fs[k])}")
    for reason in r.get("trigger_reasons", []):
        print(f"  trigger: {reason}")
    tag = {"directly_supported": "[+]", "possible": "[~]", "insufficient_evidence": "[-]"}
    for ex in r.get("trigger_explanations", []):
        print(f"\n  {tag.get(ex.get('classification'), '[?]')} {ex.get('change', '')}")
        print(f"      {ex.get('narrative') or ex.get('direct_cause', '')}")
        if ex.get("quote"):
            print(f"      \"{ex['quote'][:140]}\"")
    for rf in r.get("risk_flags", []):
        print(f"  risk [{rf.get('severity', '')}] {rf.get('title', '')}")
    if r.get("final_summary"):
        print(f"\n  Summary: {r['final_summary']}")
    if r.get("error"):
        print(f"\n  [ERROR] {r['error']}")


def run_one(graph, symbol: str, year: int) -> dict:
    print(f"\n[-] {symbol} {fy_label(year)} ", end="", flush=True)
    t0 = time.time()
    try:
        result = to_output(symbol, year, graph.invoke({"company": symbol, "year": year}))
        print(f"done ({time.time() - t0:.1f}s)")
    except Exception as exc:  # noqa: BLE001 — record and continue the batch
        print(f"ERROR ({time.time() - t0:.1f}s): {exc}")
        result = {"company": symbol, "year": year, "fy_label": fy_label(year), "error": str(exc),
                  "trigger_explanations": [], "insight_bullets": [], "final_summary": "", "report_ready": False}
    print_result(result)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{symbol}_{year}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"  saved -> {path}")
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Trigger-year analysis with the LangGraph agent workflow")
    ap.add_argument("--company", help="NSE symbol or company name")
    ap.add_argument("--year", type=int, help="fiscal END year (2025 = FY2024-25)")
    ap.add_argument("--all-triggers", action="store_true", help="every clean trigger year in the knowledge base")
    ap.add_argument("--list-triggers", action="store_true", help="list trigger years and exit (no LLM calls)")
    ap.add_argument("--skip-done", action="store_true", help="skip pairs that already have an output file")
    args = ap.parse_args(argv)

    if args.list_triggers:
        rows = _trigger_rows()
        print(f"Clean trigger years ({len(rows)}):")
        for sym, yr, reasons in rows:
            print(f"  {sym:<12} {fy_label(yr)}  {'; '.join(json.loads(reasons or '[]'))}")
        return

    if args.all_triggers:
        pairs = [(s, y) for s, y, _ in _trigger_rows()]
    elif args.company:
        co = config.resolve_company(args.company)
        if not co:
            ap.error(f"unknown company {args.company!r}")
        lo, hi = config.DEFAULT_FY_RANGE
        pairs = [(co.symbol, args.year)] if args.year else [(co.symbol, y) for y in range(lo, hi + 1)]
    else:
        ap.print_help()
        return
    if args.skip_done:
        pairs = [(s, y) for s, y in pairs if not (OUT / f"{s}_{y}.json").exists()]
    if not pairs:
        print("Nothing to run.")
        return

    from src.agents.graph_design import build_graph
    graph = build_graph()
    ready = sum(bool(run_one(graph, s, y).get("report_ready")) for s, y in pairs)
    print(f"\n{ready}/{len(pairs)} report-ready -> {OUT}")


if __name__ == "__main__":
    main()
