"""
Knowledge base: records -> SQLite, trend & trigger flags, charts.

    python scripts/run/run_knowledge_base.py               # build DB + trends + charts
    python scripts/run/run_knowledge_base.py --no-charts
    python scripts/run/run_knowledge_base.py --trends-only # recompute trends on an existing DB
    python scripts/run/run_knowledge_base.py --design      # print the agent workflow design

Output  data/knowledge/knowledge.db, data/knowledge/charts/
"""
import sys

import _bootstrap

_bootstrap.setup()

from src import config


def _banner(text):
    print("=" * 60 + f"\n  {text}\n" + "=" * 60)


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--design" in args:
        from src.agents.graph_design import DESIGN_SUMMARY
        print(DESIGN_SUMMARY)
        sys.exit(0)

    if "--trends-only" not in args:
        _banner("1/3  Building knowledge base")
        from src.knowledge.db_builder import build_knowledge_base
        build_knowledge_base().close()

    _banner("2/3  Trend analysis & trigger flags")
    from src.analysis.trend_analyzer import run_trend_analysis
    run_trend_analysis()

    if "--no-charts" not in args:
        _banner("3/3  Charts")
        from src.visualization.charts import generate_all_charts
        generate_all_charts()

    print(f"\nKnowledge base: {config.DB_PATH}\nCharts:         {config.CHARTS_DIR}")
