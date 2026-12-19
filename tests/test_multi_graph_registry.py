from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import sys


try:
    import flask  # noqa: F401
except ModuleNotFoundError:
    flask_stub = ModuleType("flask")
    flask_stub.g = SimpleNamespace()
    flask_stub.has_request_context = lambda: False
    flask_stub.request = SimpleNamespace()
    sys.modules["flask"] = flask_stub

try:
    import neo4j  # noqa: F401
except ModuleNotFoundError:
    neo4j_stub = ModuleType("neo4j")
    neo4j_stub.GraphDatabase = SimpleNamespace(driver=None)
    sys.modules["neo4j"] = neo4j_stub

from flask import Flask
from backend import graph_registry
from backend import kg_pipeline_service
from backend.fknow_routes import register_fknow_routes
from backend.kg_pipeline_service import list_kg_versions
from kg_tool.versioning import record_triple_version


class _FakeResult:
    def consume(self) -> None:
        return None


class _FakeSession:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def run(self, statement: str) -> _FakeResult:
        self.statements.append(statement)
        return _FakeResult()


class _FakeDriver:
    def __init__(self) -> None:
        self.session_instance = _FakeSession()

    def session(self, **_kwargs: object) -> _FakeSession:
        return self.session_instance

    def close(self) -> None:
        return None


class MultiGraphRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict('os.environ', {'NEO4J_INSTANCE': ''}))
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.root_patch = patch.object(graph_registry, "GRAPH_ARTIFACT_ROOT", self.root)
        self.registry_patch = patch.object(graph_registry, "GRAPH_REGISTRY_PATH", self.root / "registry.json")
        self.root_patch.start()
        self.registry_patch.start()

    def tearDown(self) -> None:
        self.registry_patch.stop()
        self.root_patch.stop()
        self.temp_dir.cleanup()

    def _desktop(self, name, port=7687):
        directory = self.root / "desktop" / ("dbms-" + name)
        (directory / "conf").mkdir(parents=True)
        (directory / "run").mkdir()
        (directory / "run" / "neo4j-relate.pid").write_text("1")
        (directory / "relate.dbms.json").write_text(json.dumps({"name": name}))
        (directory / "conf" / "neo4j.conf").write_text(f"server.bolt.listen_address=:{port}\n")
        return directory

    def test_desktop_resolves_the_server_and_isolates_same_named_graphs(self) -> None:
        self._desktop("Cooling", 7691)
        self._desktop("Transport")
        self.enterContext(patch.object(graph_registry, "DESKTOP_DBMS_ROOT", self.root / "desktop"))
        with patch.dict("os.environ", {"NEO4J_INSTANCE": "Cooling", "NEO4J_DATABASE": "stale"}):
            self.assertEqual(graph_registry.neo4j_uri(), "bolt://127.0.0.1:7691")
            self.assertEqual(graph_registry.list_registered_graphs(), [])
            first = self._create_graph("产品甲")
            first_path = graph_registry.graph_version_history_path(first["database"])
            self.assertTrue(first["database"].startswith("kg-"))
            self.assertFalse(graph_registry.default_graph()["isDefault"])
            self.assertEqual(kg_pipeline_service.get_neo4j_config().database, first["database"])
        with patch.dict("os.environ", {"NEO4J_INSTANCE": "Transport"}):
            self.assertEqual(graph_registry.list_registered_graphs(), [])
            second = self._create_graph("产品甲")
            self.assertEqual(first["database"], second["database"])
            self.assertNotEqual(first_path, graph_registry.graph_version_history_path(second["database"]))
        self.assertFalse(graph_registry.GRAPH_REGISTRY_PATH.exists())

    def test_first_and_last_graph_in_desktop_mode(self) -> None:
        from backend import app as web

        self._desktop("Cooling")
        self.enterContext(patch.object(graph_registry, "DESKTOP_DBMS_ROOT", self.root / "desktop"))
        self.enterContext(patch.dict("os.environ", {"NEO4J_INSTANCE": "Cooling"}))
        self.enterContext(patch.object(web, "read_auth_user", return_value={"role": "editor"}))
        driver = _FakeDriver()
        self.enterContext(patch.object(graph_registry.GraphDatabase, "driver", return_value=driver))
        self.enterContext(patch.object(web, "graph_summary", side_effect=lambda graph: graph))
        client = web.create_app().test_client()
        self.assertEqual(client.get("/api/graphs").json, {"graphs": [], "defaultDatabase": ""})
        self.assertEqual(client.get("/api/graph").status_code, 400)
        created = client.post("/api/graphs", json={"name": "产品甲"})
        self.assertEqual(created.status_code, 201)
        database = created.json["graph"]["database"]
        self.assertIn("CREATE DATABASE", driver.session_instance.statements[0])
        self.assertEqual(graph_registry.default_graph_database(), database)
        self.assertEqual(client.delete("/api/graphs/" + database).status_code, 200)
        self.assertEqual(client.get("/api/graphs").json["graphs"], [])

    def test_missing_or_stopped_desktop_does_not_fall_back_to_default_port(self) -> None:
        directory = self._desktop("Cooling")
        self.enterContext(patch.object(graph_registry, "DESKTOP_DBMS_ROOT", self.root / "desktop"))
        (directory / "run" / "neo4j-relate.pid").unlink()
        for name in ("Cooling", "Missing"):
            with patch.dict("os.environ", {"NEO4J_INSTANCE": name}):
                with self.assertRaises(graph_registry.GraphRegistryError):
                    graph_registry.neo4j_uri()

    def test_default_graph_and_request_selection_are_isolated(self) -> None:
        default = graph_registry.default_graph()
        self.assertEqual(default["database"], graph_registry.configured_default_database())

        created = self._create_graph("CZ-8A 型号")
        with (
            patch.object(graph_registry, "has_request_context", return_value=True),
            patch.object(graph_registry, "_request_graph_reference", return_value=created["database"]),
            patch.object(graph_registry, "g", SimpleNamespace()),
        ):
            selected = graph_registry.select_request_graph()
            self.assertEqual(selected["database"], created["database"])
            self.assertEqual(graph_registry.request_graph_database(), created["database"])

        self.assertNotEqual(default["database"], created["database"])
        self.assertEqual(len(graph_registry.list_registered_graphs()), 2)

    def test_catalog_stops_on_shared_authentication_failure(self) -> None:
        self._create_graph("支路一")
        self._create_graph("支路二")
        for code in ("Unauthorized", "AuthenticationRateLimit", "CredentialsExpired"):
            with self.subTest(code=code), patch.object(graph_registry.GraphDatabase, "driver") as connect:
                driver = connect.return_value.__enter__.return_value
                error = RuntimeError(code)
                error.code = "Neo.ClientError.Security." + code
                driver.session.return_value.__enter__.return_value.run.side_effect = error
                summaries = graph_registry.list_graph_summaries()
                connect.assert_called_once()
                driver.session.assert_called_once()
                self.assertEqual(len(summaries), 3)
                self.assertTrue(all(not item["available"] and item["error"] == code for item in summaries))
                self.assertEqual(len(graph_registry.list_registered_graphs()), 3)

    def test_missing_graph_does_not_hide_other_databases(self) -> None:
        created = self._create_graph("可用图谱")
        with patch.object(graph_registry.GraphDatabase, "driver") as connect:
            driver = connect.return_value.__enter__.return_value
            online = MagicMock()
            online.__enter__.return_value.run.return_value.single.return_value = {"count": 5}
            driver.session.side_effect = [RuntimeError("database not found"), online]
            first, second = graph_registry.list_graph_summaries()
            connect.assert_called_once()
            self.assertFalse(first["available"])
            self.assertTrue(second["available"])
            self.assertEqual(second["database"], created["database"])
            self.assertEqual(second["nodeCount"], 5)

    def test_versions_use_a_separate_history_file_for_each_graph(self) -> None:
        first = self._create_graph("CZ-8A 型号")
        second = self._create_graph("CZ-12 型号")
        for index in range(11):
            record_triple_version(
                {"fileName": f"cz8-{index}.xlsx", "entities": [], "relations": [], "triples": []},
                {"created_nodes": 1},
                history_path=graph_registry.graph_version_history_path(first["database"]),
            )

        first_versions = list_kg_versions(graph_database=first["database"])["versions"]
        second_versions = list_kg_versions(graph_database=second["database"])["versions"]
        self.assertEqual(len(first_versions), 10)
        self.assertEqual(first_versions[0]["fileName"], "cz8-10.xlsx")
        self.assertEqual(second_versions, [])
        self.assertNotEqual(
            graph_registry.graph_version_history_path(first["database"]),
            graph_registry.graph_version_history_path(second["database"]),
        )

    def test_deleting_user_graph_drops_database_and_graph_artifacts(self) -> None:
        created = self._create_graph("CZ-8A")
        artifact_dir = graph_registry.graph_artifact_dir(created["database"])
        artifact_dir.mkdir(parents=True)
        (artifact_dir / "history.json").write_text("{}", encoding="utf-8")

        fake_driver = _FakeDriver()
        with patch.object(graph_registry.GraphDatabase, "driver", return_value=fake_driver):
            deleted = graph_registry.delete_registered_graph(created["database"])

        self.assertEqual(deleted["database"], created["database"])
        self.assertFalse(artifact_dir.exists())
        self.assertTrue(any("DROP DATABASE" in statement for statement in fake_driver.session_instance.statements))
        self.assertEqual(len(graph_registry.list_registered_graphs()), 1)

    def test_default_graph_cannot_be_deleted(self) -> None:
        with self.assertRaises(graph_registry.GraphRegistryError):
            graph_registry.delete_registered_graph(graph_registry.default_graph()["database"])

    def test_historical_version_is_saved_by_cloning_then_rolling_back_newer_versions(self) -> None:
        source = self._create_graph("CZ-8A")
        records = []
        for index in range(3):
            records.append(record_triple_version(
                {"fileName": f"v{index + 1}.xlsx", "entities": [], "relations": [], "triples": []},
                {"created_nodes": index + 1},
                history_path=graph_registry.graph_version_history_path(source["database"]),
            ))

        created_target = {
            "database": "kg-cz-8a-history-12345678",
            "name": "CZ-8A 历史副本",
            "description": "",
            "isDefault": False,
        }
        clone_summary = {
            "nodeCount": 12,
            "relationshipCount": 18,
            "elementIdMap": {"old-source": "new-source", "old-target": "new-target"},
        }
        source_history_path = graph_registry.graph_version_history_path(source["database"])
        source_history = json.loads(source_history_path.read_text(encoding="utf-8"))
        source_history["versions"][1]["write_summary"]["link_relationship_changes"] = [{
            "source_element_id": "old-source",
            "target_element_id": "old-target",
        }]
        source_history_path.write_text(json.dumps(source_history), encoding="utf-8")
        records = source_history["versions"]

        fake_indexing = ModuleType("kg_tool.indexing")
        fake_indexing.build_semantic_index = unittest.mock.Mock(side_effect=RuntimeError("index unavailable"))
        fake_neo4j_graph = ModuleType("kg_tool.neo4j_graph")
        fake_neo4j_graph.load_graph_from_neo4j = unittest.mock.Mock(return_value=SimpleNamespace())
        with (
            patch.dict(sys.modules, {
                "kg_tool.indexing": fake_indexing,
                "kg_tool.neo4j_graph": fake_neo4j_graph,
            }),
            patch.object(kg_pipeline_service, "create_registered_graph", return_value=created_target),
            patch.object(kg_pipeline_service, "_clone_neo4j_database_contents", return_value=clone_summary),
            patch.object(kg_pipeline_service, "rollback_triple_version_record", return_value={"rolled_back": True}) as rollback,
            patch.object(kg_pipeline_service, "touch_graph"),
            patch.object(kg_pipeline_service, "graph_summary", return_value={**created_target, "available": True}),
        ):
            result = kg_pipeline_service.save_kg_version_as_new_graph(
                records[1]["version_id"],
                created_target["name"],
                source_database=source["database"],
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["copiedVersions"], 2)
        self.assertEqual(result["rolledBackVersions"], 1)
        rollback.assert_called_once()
        rolled_record = rollback.call_args.args[1]
        self.assertEqual(rolled_record["version_id"], records[2]["version_id"])
        target_history = json.loads(
            graph_registry.graph_version_history_path(created_target["database"]).read_text(encoding="utf-8")
        )
        self.assertEqual(
            [item["version_id"] for item in target_history["versions"]],
            [records[0]["version_id"], records[1]["version_id"]],
        )
        saved_link_change = target_history["versions"][1]["write_summary"]["link_relationship_changes"][0]
        self.assertEqual(saved_link_change["source_element_id"], "new-source")
        self.assertEqual(saved_link_change["target_element_id"], "new-target")

    def test_rollback_endpoint_checks_graph_and_restores_only_its_newer_versions(self) -> None:
        first = self._create_graph("图谱 A")
        second = self._create_graph("图谱 B")

        def add_version(graph, file_name):
            return record_triple_version(
                {"fileName": file_name},
                {"entity_changes": [{"entity_id": file_name, "created": True}]},
                history_path=graph_registry.graph_version_history_path(graph["database"]),
            )["version_id"]

        target = add_version(first, "a1.xlsx")
        add_version(first, "a2.xlsx")
        latest = add_version(first, "a3.xlsx")
        other = add_version(second, "b1.xlsx")
        app = Flask(__name__)

        @app.before_request
        def select_graph():
            graph_registry.select_request_graph()

        register_fknow_routes(app)
        client = app.test_client()
        headers = {"X-KG-Database": first["database"]}

        def restore(version_id, expected_latest_id=latest):
            return client.post(
                "/api/kg/rollback",
                json={"targetVersionId": version_id, "expectedLatestVersionId": expected_latest_id},
                headers=headers,
            )

        with patch("kg_tool.versioning._import_driver") as import_driver:
            driver = import_driver.return_value.driver.return_value
            tx = driver.session.return_value.__enter__.return_value.begin_transaction.return_value
            self.assertEqual(restore(other).status_code, 409)
            self.assertEqual(restore(target, target).status_code, 409)
            driver.session.assert_not_called()

            with patch("kg_tool.versioning._delete_node", side_effect=[1, RuntimeError("write failed")]):
                self.assertEqual(restore(target).status_code, 500)
            tx.rollback.assert_called_once()
            self.assertEqual(len(client.get("/api/kg/versions", headers=headers).json["versions"]), 3)

            with (
                patch("kg_tool.versioning._delete_node", return_value=1) as delete_node,
                patch("kg_tool.pipeline.load_graph_from_neo4j", side_effect=RuntimeError("index unavailable")),
            ):
                response = restore(target)
            self.assertEqual(response.status_code, 200, response.json)
            tx.commit.assert_called_once()
            driver.session.assert_called_with(database=first["database"])
            self.assertEqual([call.args[1]["entity_id"] for call in delete_node.call_args_list], ["a3.xlsx", "a2.xlsx"])
            self.assertEqual(response.json["summary"]["rollback"]["rolled_back_versions"], 2)
            self.assertEqual([item["versionId"] for item in response.json["history"]["versions"]], [target])
            self.assertEqual([item["versionId"] for item in list_kg_versions(graph_database=second["database"])["versions"]], [other])

    def _create_graph(self, name: str) -> dict[str, object]:
        fake_driver = _FakeDriver()
        with patch.object(graph_registry.GraphDatabase, "driver", return_value=fake_driver):
            graph = graph_registry.create_registered_graph(name)
        self.assertTrue(any("CREATE DATABASE" in statement for statement in fake_driver.session_instance.statements))
        return graph


if __name__ == "__main__":
    unittest.main()
