"""只对本次新建的临时库或显式指定的空测试库进行操作。"""

import os
import secrets
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from kg_tool.neo4j_graph import Neo4jConfig


def runtime():
    cache = Path.home() / ".Neo4jDesktop2/Cache"
    javas = sorted(cache.glob("runtime/zulu25*/bin/java.exe"))
    libs = sorted(cache.glob("dbmss/neo4j-*/lib/neo4j-20*.jar"))
    if not javas or not libs:
        raise RuntimeError("本机未找到 Neo4j Desktop 运行环境。可用命令行 --database 指定已启动的空测试库。")
    return javas[-1], libs[0].parent


@contextmanager
def temporary_database():
    """独立数据目录，端口由 OS 分配，仅读取本实例日志公布的 Bolt 地址。"""
    from neo4j import GraphDatabase

    java, lib = runtime()
    with tempfile.TemporaryDirectory(prefix="jh_table_") as temp:
        home = Path(temp)
        conf = home / "conf"
        conf.mkdir()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        (conf / "neo4j.conf").write_text(
            "server.default_listen_address=127.0.0.1\n"
            f"server.bolt.enabled=true\nserver.bolt.listen_address=127.0.0.1:{port}\n"
            "server.http.enabled=false\nserver.https.enabled=false\n"
            "server.memory.pagecache.size=64m\ndbms.security.auth_enabled=true\n"
            "dbms.usage_report.enabled=false\n",
            encoding="ascii",
        )
        cmd = [
            str(java),
            "-Xms128m",
            "-Xmx384m",
            "-XX:+UseG1GC",
            "--enable-native-access=ALL-UNNAMED",
            "-cp",
            str(lib / "*"),
            "org.neo4j.server.Neo4jCommunity",
            f"--home-dir={home}",
            f"--config-dir={conf}",
        ]
        with (home / "startup.log").open("wb") as logfile:
            proc = subprocess.Popen(
                cmd,
                cwd=home,
                stdout=logfile,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                log = home / "logs/neo4j.log"
                deadline = time.monotonic() + 75
                while proc.poll() is None and time.monotonic() < deadline:
                    data = log.read_text(encoding="utf8", errors="replace") if log.exists() else ""
                    if f"Bolt enabled on 127.0.0.1:{port}." in data and " Started." in data:
                        break
                    time.sleep(0.25)
                else:
                    tail = (log if log.exists() else home / "startup.log").read_text(
                        encoding="utf8", errors="replace"
                    )
                    raise RuntimeError("临时 Neo4j 未启动，请检查本机运行环境。\n" + tail[-800:])
                uri = f"bolt://127.0.0.1:{port}"
                pwd = secrets.token_urlsafe(32)
                with (
                    GraphDatabase.driver(uri, auth=("neo4j", "neo4j")) as driver,
                    driver.session(database="system") as s,
                ):
                    s.run("ALTER CURRENT USER SET PASSWORD FROM $old TO $new", old="neo4j", new=pwd).consume()
                yield Neo4jConfig(uri, "neo4j", pwd, "neo4j")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()


@contextmanager
def test_database(a):
    if not a.database:
        with temporary_database() as config:
            yield config
    else:
        from getpass import getpass

        password = os.environ.get("NEO4J_PASSWORD") or getpass("空测试库密码（不回显） ")
        yield Neo4jConfig(a.uri, a.user, password, a.database)


def ensure_empty(session):
    if session.run("MATCH (n) RETURN 1 AS present LIMIT 1").single() is not None:
        raise ValueError("测试库已有数据，已停止写入。请指定独立空库或使用默认临时库。")


@contextmanager
def imported_session(config, payload, progress):
    from neo4j import GraphDatabase

    from kg_tool.triple_ingest import ingest_triples_json

    with GraphDatabase.driver(
        config.uri, auth=(config.user, config.password), connection_timeout=8
    ) as driver:
        with driver.session(database=config.database) as session:
            ensure_empty(session)
            progress("正在调用项目写入程序，写入独立测试库…")
            if payload["entities"] or payload["triples"]:
                ingest_triples_json(payload, config, run_linking=False, record_version=False)
            yield session


def read_all(session):
    with session.begin_transaction() as tx:
        node_count = tx.run("MATCH (n) RETURN count(n) AS n").single()["n"]
        # 全库仅包含本次输入。读回全部有向边，不先按预期筛选，避免漏计错边。
        rows = tx.run("""
                    MATCH (a)-[r]->(b)
                    RETURN labels(a), a.name, a.owner, type(r), labels(b), b.name, b.owner, r.source_rows
                """)
        return node_count, [record.values() for record in rows]
