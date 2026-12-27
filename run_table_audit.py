"""不传参数时打开窗口。命令行用法见 --help。"""

import argparse
import os
import sys
from pathlib import Path

from table_audit.audit import render, run
from table_audit.baseline import preview
from table_audit.matching import confirm_cli


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or list(argv) == ["--example"]:
        from table_audit.window import launch

        launch(example=bool(argv))
        return 0
    cli = argparse.ArgumentParser(
        description="表格预期、项目抽取和 Neo4j 抽样核验",
        epilog="不带参数打开空白窗口。单独使用 --example 打开系统与单机故障排查样例预览。",
    )
    cli.add_argument("table", type=Path, help="CSV 或 XLSX")
    cli.add_argument("--ontology", required=True, type=Path, help="系统本体 JSON")
    cli.add_argument("--version", type=int)
    cli.add_argument("--sheet")
    cli.add_argument("--header", type=int, default=1)
    cli.add_argument("--depth", type=int, default=1)
    cli.add_argument("--encoding", default="utf-8-sig", choices=["utf-8-sig", "gb18030"])
    cli.add_argument("--seed", type=int, default=42)
    cli.add_argument("--out", type=Path, help="空目录，默认按时间新建")
    cli.add_argument("--database", help="显式写入已启动的独立空库并保留，默认创建临时库")
    cli.add_argument("--uri", default=os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687"))
    cli.add_argument("--user", default=os.environ.get("NEO4J_USER", "neo4j"))
    a = cli.parse_args(argv)
    if a.database and (a.database.strip().lower() == "system" or not a.database.strip()):
        cli.error("请指定普通测试库")
    snapshot = preview(a)
    m, _, _, plan = snapshot
    print(f"{a.table.name} · {m['工作表']} · {m['数据行']} 行 · {m['本体名称']} V{m['版本']}")
    print(
        f"确认后写入指定空库 {a.database}，测试后保留。"
        if a.database
        else "使用独立临时 Neo4j，结束后自动清理。"
    )
    mapping = confirm_cli(plan)
    if mapping is None:
        print("已取消，未抽取或写入。")
        return 0
    try:
        result = run(a, snapshot, mapping)
    finally:
        if a.out and a.out.exists():
            print(f"输出目录 {a.out.resolve()}")
    print(render(result))
    return {"通过": 0, "不通过": 1, "待复核": 3}[result["判定"]]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt):
        print("已取消")
        sys.exit(130)
    except Exception as e:
        print(f"测试未完成。{type(e).__name__} {e}", file=sys.stderr)
        sys.exit(2)
