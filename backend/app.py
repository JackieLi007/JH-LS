from __future__ import annotations

import os
import hmac
import json
import re
import secrets
import shutil
import sys
import time
import traceback
import zipfile
from collections import defaultdict, deque
from collections.abc import Callable
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest
from uuid import uuid4

from flask import Flask, current_app, g, has_request_context, jsonify, request
from flask_cors import CORS
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from neo4j import GraphDatabase
from neo4j.exceptions import TransientError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.offline_config import configure_offline_environment, offline_enabled, url_allowed_in_offline
from backend.fknow_routes import register_fknow_routes
from backend.system_log import install_request_logging, log
from backend.ontology_routes import ontology_api
from backend.ontology_attributes import attribute_patch, attribute_value_kind, stored_attribute_property_key
from backend.graph_ontology_service import (
    OBSERVED_ONTOLOGY_ID,
    graph_node_attribute_definitions,
    graph_node_ontology_type,
    graph_ontology_catalog,
)
from backend.graph_registry import (
    GraphRegistryError,
    create_registered_graph,
    delete_registered_graph,
    default_graph_database,
    graph_operation_lock,
    graph_summary,
    graph_version_history_path,
    list_graph_summaries,
    neo4j_password as get_neo4j_password,
    neo4j_uri as get_neo4j_uri,
    neo4j_user as get_neo4j_username,
    request_graph_database,
    select_request_graph,
    touch_graph,
)
from backend.fault_query_config import (
    fault_query_config,
    relation_group_for_edge,
    semantic_role_for_node,
)
from kg_tool.search_text import SYNONYM_GROUPS, build_search_text
from kg_tool.graph_edits import GraphEdit
from kg_tool.versioning import list_triple_versions, record_triple_version

configure_offline_environment()

DEFAULT_LOCAL_LLM_BASE_URL = 'http://192.168.102.240:8866/v1'
DEFAULT_LOCAL_LLM_MODEL = 'Qwen3-Next-80B-A3B-Instruct'
DEFAULT_BERT_MODEL_NAME = 'bert-base-chinese'
ATTRIBUTE_MATERIALIZE_LOCK = Lock()
FAULT_SEARCH_INDEX_LOCK = Lock()
FAULT_SEARCH_INDEX_READY: set[str] = set()
FAULT_SEARCH_INDEX_NAME = 'fault_node_search'
FAULT_TOP_MATCH_LIMIT = 5
FAULT_CHAIN_RANK_CRITERIA = (
    ('entityEntryPriority', -1),
    ('unrelatedPenalty', 1),
    ('faultChainScore', -1),
    ('finalRelevanceScore', -1),
    ('subjectMatchScore', -1),
)

FMEA_QUERY_ENGINE = 'unit-system-index-v5'
FMEA_SEARCH_INDEX_NAME = 'fmea_unit_system_search'
FMEA_SEARCH_INDEX_READY: set[str] = set()
FMEA_SEARCH_INDEX_LOCK = Lock()
FMEA_ENTITY_LABELS = {'单机', 'Machine', '系统', 'System'}
FMEA_FAULT_LABELS = {
    '单机级故障模式', 'UnitFailureMode', '系统级故障模式', 'SystemFailureMode',
}

FMEA_NEIGHBORS_QUERY = '''
    UNWIND $nodeIds AS nodeId
    MATCH (node) WHERE elementId(node) = nodeId
    OPTIONAL MATCH (node)-[relation]-(neighbor)
    WHERE ($relationTypes IS NULL OR type(relation) IN $relationTypes)
      AND (NOT $valueOnly OR any(label IN labels(neighbor) WHERE label IN $valueLabels))
    RETURN {id: elementId(node), labels: labels(node), props: properties(node)} AS node,
           CASE WHEN neighbor IS NULL THEN null ELSE
               {id: elementId(neighbor), labels: labels(neighbor), props: properties(neighbor)}
           END AS neighbor,
           CASE WHEN relation IS NULL THEN null ELSE
               {source: elementId(startNode(relation)), relation: type(relation),
                target: elementId(endNode(relation))}
           END AS edge
'''

FMEA_FIELD_ALIASES = {
    'productName': ('productName', '产品名称', 'owner'),
    'function': ('function', '功能'),
    'faultReason': ('faultReason', '故障原因'),
    'countermeasures': ('countermeasures', '对应措施', '应对措施', '设计措施'),
    'taskPhase': ('taskPhase', '任务阶段', '发生阶段'),
    'singlePoint': ('singlePoint', '是否单点'),
    'severityCategory': ('severityCategory', '严酷度类别', '严酷度等级', '严酷度'),
    'occurrenceRating': ('occurrenceRating', '发生概率等级', '发生概率'),
}

FMEA_RELATION_FIELDS = {
    'HAS_FUNCTION': 'function',
    'SOLUTION': 'countermeasures',
    'OCCURRENCE_STAGE': 'taskPhase',
    'YES_OR_NO': 'singlePoint',
    'LEVEL_CLASSIFICATION': 'severityCategory',
    'PROBABILITY': 'occurrenceRating',
    **{alias: field for field, aliases in FMEA_FIELD_ALIASES.items() for alias in aliases},
}

FMEA_ATTRIBUTE_LABELS = {
    'OccurrenceStage': 'taskPhase', 'ProbabilityLevel': 'occurrenceRating',
    'SeverityLevel': 'severityCategory', 'SinglePoint': 'singlePoint',
    **{alias: field for field, aliases in FMEA_FIELD_ALIASES.items() for alias in aliases},
}

AUTH_COOKIE_NAME = 'jh_auth'
AUTH_SESSION_MAX_AGE = 12 * 60 * 60
AUTH_RUNTIME_SECRET = secrets.token_urlsafe(32)
AUTH_PUBLIC_API_PATHS = {
    '/api/auth/login',
    '/api/auth/logout',
    '/api/auth/me',
}
AUTH_EDITOR_API_RULES = {
    ('GET', '/api/kg/versions'),
    ('POST', '/api/kg/versions/compare'),
    ('POST', '/api/graph/nodes'),
    ('POST', '/api/parse-preview'),
    ('POST', '/api/extract'),
    ('POST', '/api/kg/build'),
    ('POST', '/api/kg/rollback'),
    ('POST', '/api/kg/versions/save-as'),
    ('POST', '/api/graphs'),
}


class FaultQueryBertError(RuntimeError):
    pass


class FaultChainQueryProfiler:
    def __init__(self) -> None:
        self.started_at = time.perf_counter()

    def record(self, step: str, started_at: float, **metrics: Any) -> float:
        ended_at = time.perf_counter()
        details = ' '.join(f'{key}={value}' for key, value in metrics.items())
        print(
            f"[FaultChainQuery] step={step} start={started_at:.6f} end={ended_at:.6f} "
            f"cost={(ended_at - started_at) * 1000:.1f}ms"
            + (f' {details}' if details else ''),
            flush=True,
        )
        return ended_at

    def total(self, **metrics: Any) -> None:
        ended_at = time.perf_counter()
        details = ' '.join(f'{key}={value}' for key, value in metrics.items())
        print(
            f"[FaultChainQuery] total={(ended_at - self.started_at) * 1000:.1f}ms"
            + (f' {details}' if details else ''),
            flush=True,
        )


def current_fault_chain_profiler() -> FaultChainQueryProfiler | None:
    if not has_request_context():
        return None
    profiler = getattr(g, 'fault_chain_profiler', None)
    return profiler if isinstance(profiler, FaultChainQueryProfiler) else None


def record_fault_chain_step(step: str, started_at: float, **metrics: Any) -> None:
    profiler = current_fault_chain_profiler()
    if profiler:
        profiler.record(step, started_at, **metrics)


RELATION_LABELS = {
    'HAS_FAILURE_MODE': '故障模式',
    'HAS_FUNCTION': '功能',
    'HAS': '有',
    'INCLUDE': '包含',
    'LEADS_TO': '导致',
    'LEVEL_CLASSIFICATION': '严酷度等级',
    'OCCURRENCE_STAGE': '发生阶段',
    'PROBABILITY': '发生概率',
    'SOLUTION': '设计措施',
    'YES_OR_NO': '是否单点',
}

FAULT_CHAIN_RELATION_TYPES = {
    'HAS_FAILURE_MODE',
    'HAS',
    'INCLUDE',
    'LEADS_TO',
    'LEVEL_CLASSIFICATION',
    'OCCURRENCE_STAGE',
    'PROBABILITY',
    'SOLUTION',
    'YES_OR_NO',
}

FAULT_CHAIN_RELATION_LABELS = {RELATION_LABELS[relation] for relation in FAULT_CHAIN_RELATION_TYPES}

ATTRIBUTE_RELATION_TYPES = {
    'LEVEL_CLASSIFICATION',
    'OCCURRENCE_STAGE',
    'PROBABILITY',
    'SOLUTION',
    'YES_OR_NO',
}

ATTRIBUTE_RELATION_LABELS = {RELATION_LABELS[relation] for relation in ATTRIBUTE_RELATION_TYPES}

RELATION_TYPE_ALIASES = {
    'HAS_FAILURE_MODE': ('HAS_FAILURE_MODE', '故障模式', '具有故障模式', '存在故障'),
    'HAS_FUNCTION': ('HAS_FUNCTION', '具有功能', '功能'),
    'HAS': ('HAS', '有'),
    'INCLUDE': ('INCLUDE', '包含'),
    'LEADS_TO': ('LEADS_TO', '导致'),
    'LEVEL_CLASSIFICATION': ('LEVEL_CLASSIFICATION', '等级分类', '严酷度等级'),
    'OCCURRENCE_STAGE': ('OCCURRENCE_STAGE', '发生阶段'),
    'PROBABILITY': ('PROBABILITY', '发生概率'),
    'SOLUTION': ('SOLUTION', '解决措施', '设计措施'),
    'YES_OR_NO': ('YES_OR_NO', '是否单点'),
}

RELATION_OPERATION_SPECS = {
    '发生阶段': {'canonical': 'OCCURRENCE_STAGE', 'label': '发生阶段', 'node_label': '发生阶段'},
    '是否单点': {'canonical': 'YES_OR_NO', 'label': '是否单点', 'node_label': '是否单点'},
    '严酷度等级': {'canonical': 'LEVEL_CLASSIFICATION', 'label': '严酷度等级', 'node_label': '严酷度等级'},
    '发生概率': {'canonical': 'PROBABILITY', 'label': '发生概率', 'node_label': '发生概率'},
    '设计措施': {'canonical': 'SOLUTION', 'label': '设计措施', 'node_label': '设计措施'},
}

ATTRIBUTE_PROPERTY_NAMES = tuple(RELATION_OPERATION_SPECS.keys())

ONTOLOGY_PLACEHOLDER_NODE_NAMES = {
    '总体',
    '总体功能',
    '总体级故障模式',
    '总体级故障现象',
    '系统',
    '系统功能',
    '系统级故障模式',
    '系统级故障现象',
    '单机',
    '单机功能',
    '单机级故障模式',
    '单机级故障现象',
    '组件',
    '零部组件',
    '零部组件功能',
    '组件级故障模式',
    '组件级故障现象',
    '功能',
    '属性',
    '发生阶段',
    '是否单点',
    '严酷度等级',
    '发生概率',
    '设计措施',
}

LABEL_META = {
    'Component': {'level': '组件', 'node_type': 'component', 'priority': 'P2', 'status': '结构对象'},
    'Machine': {'level': '单机', 'node_type': 'component', 'priority': 'P2', 'status': '单机对象'},
    'System': {'level': '系统', 'node_type': 'component', 'priority': 'P2', 'status': '系统对象'},
    'Function': {'level': '功能', 'node_type': 'component', 'priority': 'P3', 'status': '功能定义'},
    'Attribute': {'level': '属性', 'node_type': 'condition', 'priority': 'P3', 'status': '属性定义'},
    'ComponentFailureMode': {'level': '组件级故障模式', 'node_type': 'root-cause', 'priority': 'P1', 'status': '待排查'},
    'UnitFailureMode': {'level': '单机级故障模式', 'node_type': 'fault', 'priority': 'P1', 'status': '重点关注'},
    'SystemFailureMode': {'level': '系统级故障模式', 'node_type': 'impact', 'priority': 'P1', 'status': '系统影响'},
    'OverallFailureMode': {'level': '总体级故障模式', 'node_type': 'impact', 'priority': 'P1', 'status': '总体影响'},
    'OccurrenceStage': {'level': '发生阶段', 'node_type': 'condition', 'priority': 'P3', 'status': '工况条件'},
    'ProbabilityLevel': {'level': '发生概率', 'node_type': 'condition', 'priority': 'P3', 'status': '风险评估'},
    'SeverityLevel': {'level': '严酷度等级', 'node_type': 'condition', 'priority': 'P2', 'status': '风险评估'},
    'SinglePoint': {'level': '是否单点', 'node_type': 'condition', 'priority': 'P2', 'status': '判定条件'},
    'DesignMeasure': {'level': '设计措施', 'node_type': 'condition', 'priority': 'P2', 'status': '建议措施'},
    '组件': {'level': '组件', 'node_type': 'component', 'priority': 'P2', 'status': '结构对象'},
    '零部组件': {'level': '零部组件', 'node_type': 'component', 'priority': 'P2', 'status': '结构对象'},
    '单机': {'level': '单机', 'node_type': 'component', 'priority': 'P2', 'status': '单机对象'},
    '系统': {'level': '系统', 'node_type': 'component', 'priority': 'P2', 'status': '系统对象'},
    '总体': {'level': '总体', 'node_type': 'component', 'priority': 'P2', 'status': '总体对象'},
    '功能': {'level': '功能', 'node_type': 'component', 'priority': 'P3', 'status': '功能定义'},
    '单机功能': {'level': '单机功能', 'node_type': 'component', 'priority': 'P3', 'status': '功能定义'},
    '系统功能': {'level': '系统功能', 'node_type': 'component', 'priority': 'P3', 'status': '功能定义'},
    '总体功能': {'level': '总体功能', 'node_type': 'component', 'priority': 'P3', 'status': '功能定义'},
    '零部组件功能': {'level': '零部组件功能', 'node_type': 'component', 'priority': 'P3', 'status': '功能定义'},
    '属性': {'level': '属性', 'node_type': 'condition', 'priority': 'P3', 'status': '属性定义'},
    '属性值': {'level': '属性值', 'node_type': 'condition', 'priority': 'P3', 'status': '属性值'},
    '发生阶段': {'level': '发生阶段', 'node_type': 'condition', 'priority': 'P3', 'status': '工况条件'},
    '发生概率': {'level': '发生概率', 'node_type': 'condition', 'priority': 'P3', 'status': '风险评估'},
    '严酷度等级': {'level': '严酷度等级', 'node_type': 'condition', 'priority': 'P2', 'status': '风险评估'},
    '是否单点': {'level': '是否单点', 'node_type': 'condition', 'priority': 'P2', 'status': '判定条件'},
    '设计措施': {'level': '设计措施', 'node_type': 'condition', 'priority': 'P2', 'status': '建议措施'},
    '组件级故障模式': {'level': '组件级故障模式', 'node_type': 'root-cause', 'priority': 'P1', 'status': '待排查'},
    '单机级故障模式': {'level': '单机级故障模式', 'node_type': 'fault', 'priority': 'P1', 'status': '重点关注'},
    '系统级故障模式': {'level': '系统级故障模式', 'node_type': 'impact', 'priority': 'P1', 'status': '系统影响'},
    '总体级故障模式': {'level': '总体级故障模式', 'node_type': 'impact', 'priority': 'P1', 'status': '总体影响'},
    '组件级故障现象': {'level': '组件级故障现象', 'node_type': 'impact', 'priority': 'P2', 'status': '故障现象'},
    '单机级故障现象': {'level': '单机级故障现象', 'node_type': 'impact', 'priority': 'P2', 'status': '故障现象'},
    '系统级故障现象': {'level': '系统级故障现象', 'node_type': 'impact', 'priority': 'P2', 'status': '故障现象'},
    '总体级故障现象': {'level': '总体级故障现象', 'node_type': 'impact', 'priority': 'P2', 'status': '故障现象'},
    '故障现象': {'level': '故障现象', 'node_type': 'impact', 'priority': 'P2', 'status': '故障现象'},
}

LABEL_COLUMNS = {
    'Component': 10, '组件': 10, '零部组件': 10, 'Machine': 10, '单机': 10,
    'System': 22, '系统': 22, 'Function': 22, '功能': 22, '单机功能': 22, '系统功能': 22, '总体功能': 22, '零部组件功能': 22,
    'Attribute': 22, '属性': 22, '属性值': 22,
    'ComponentFailureMode': 38, '组件级故障模式': 38,
    'UnitFailureMode': 52, '单机级故障模式': 52,
    'SystemFailureMode': 68, '系统级故障模式': 68,
    'OverallFailureMode': 84, '总体级故障模式': 84,
    'OccurrenceStage': 84, '发生阶段': 84, 'ProbabilityLevel': 84, '发生概率': 84,
    'SeverityLevel': 96, '严酷度等级': 96, 'SinglePoint': 96, '是否单点': 96, 'DesignMeasure': 96, '设计措施': 96,
    '故障现象': 84, '组件级故障现象': 84, '单机级故障现象': 84, '系统级故障现象': 84, '总体级故障现象': 84,
}

QUERY_FIELDS = {'name': 'name', 'owner': 'owner', 'raw_text': 'rawText', 'key': 'key'}

GROUP_ORDER = {'总体': 0, '系统': 1, '单体': 2, '组件': 3, '功能': 4, '其他': 5}

LEVEL_ORDER = {
    '总体级故障模式': 0,
    '系统': 1,
    '系统级故障模式': 2,
    '单机': 3,
    '单机级故障模式': 4,
    '组件': 5,
    '组件级故障模式': 6,
    '功能': 7,
    '属性': 8,
    '属性值': 8,
    '发生阶段': 9,
    '发生概率': 10,
    '严酷度等级': 11,
    '是否单点': 12,
    '设计措施': 13,
    '故障现象': 14,
    '组件级故障现象': 14,
    '单机级故障现象': 14,
    '系统级故障现象': 14,
    '总体级故障现象': 14,
}

LEVEL_GROUP = {
    '总体级故障模式': '总体',
    '系统': '系统',
    '系统级故障模式': '系统',
    '单机': '单体',
    '单机级故障模式': '单体',
    '组件': '组件',
    '组件级故障模式': '组件',
    '功能': '功能',
    '属性': '其他',
    '属性值': '其他',
    '发生阶段': '其他',
    '发生概率': '其他',
    '严酷度等级': '其他',
    '是否单点': '其他',
    '设计措施': '其他',
    '故障现象': '其他',
    '组件级故障现象': '组件',
    '单机级故障现象': '单体',
    '系统级故障现象': '系统',
    '总体级故障现象': '总体',
}


STAGE_DEFINITIONS = [
    {
        'key': 'component',
        'title': '组件级',
        'levels': {'组件'},
        'preference': {'组件': 0},
    },
    {
        'key': 'unit',
        'title': '单体级',
        'levels': {'单机', '单机级故障模式'},
        'preference': {'单机级故障模式': 0, '单机': 1},
    },
    {
        'key': 'system',
        'title': '系统级',
        'levels': {'系统', '系统级故障模式'},
        'preference': {'系统级故障模式': 0, '系统': 1},
    },
    {
        'key': 'overall',
        'title': '总体级',
        'levels': {'总体级故障模式'},
        'preference': {'总体级故障模式': 0},
    },
]

SUPPORT_LEVELS = {
    '属性',
    '属性值',
    '发生阶段',
    '发生概率',
    '严酷度等级',
    '是否单点',
    '设计措施',
    '故障现象',
    '组件级故障现象',
    '单机级故障现象',
    '系统级故障现象',
    '总体级故障现象',
}
FAULT_CHAIN_SUPPORT_LEVELS = SUPPORT_LEVELS


def auth_users() -> dict[str, dict[str, str]]:
    editor_username = os.environ.get('AUTH_EDITOR_USERNAME', 'admin').strip() or 'admin'
    viewer_username = os.environ.get('AUTH_VIEWER_USERNAME', 'viewer').strip() or 'viewer'
    return {
        editor_username: {
            'username': editor_username,
            'password': os.environ.get('AUTH_EDITOR_PASSWORD', 'admin123'),
            'displayName': os.environ.get('AUTH_EDITOR_DISPLAY_NAME', '本体管理员').strip() or '本体管理员',
            'role': 'editor',
            'homePath': '/ontology-builder',
        },
        viewer_username: {
            'username': viewer_username,
            'password': os.environ.get('AUTH_VIEWER_PASSWORD', 'viewer123'),
            'displayName': os.environ.get('AUTH_VIEWER_DISPLAY_NAME', '查询用户').strip() or '查询用户',
            'role': 'viewer',
            'homePath': '/ontology',
        },
    }


def auth_serializer() -> URLSafeTimedSerializer:
    secret = os.environ.get('AUTH_SECRET_KEY', '').strip() or AUTH_RUNTIME_SECRET
    return URLSafeTimedSerializer(secret, salt='jh-auth-session')


def public_auth_user(user: dict[str, str]) -> dict[str, str]:
    return {
        'username': user['username'],
        'displayName': user['displayName'],
        'role': user['role'],
        'homePath': user['homePath'],
    }


def create_auth_token(user: dict[str, str]) -> str:
    return auth_serializer().dumps({
        'username': user['username'],
        'role': user['role'],
    })


def read_auth_user() -> dict[str, str] | None:
    token = request.cookies.get(AUTH_COOKIE_NAME, '').strip()
    if not token:
        return None
    try:
        payload = auth_serializer().loads(token, max_age=AUTH_SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None

    username = str(payload.get('username') or '').strip() if isinstance(payload, dict) else ''
    role = str(payload.get('role') or '').strip() if isinstance(payload, dict) else ''
    user = auth_users().get(username)
    if not user or user['role'] != role:
        return None
    return user


def editor_api_required() -> bool:
    if request.blueprint == ontology_api.name:
        return True
    if request.method in {'GET', 'PATCH', 'DELETE'} and request.path.startswith('/api/graph/nodes/'):
        return True
    if request.method in {'PATCH', 'DELETE'} and request.path.startswith('/api/graphs/'):
        return True
    return (request.method, request.path) in AUTH_EDITOR_API_RULES


def auth_cookie_secure() -> bool:
    return os.environ.get('AUTH_COOKIE_SECURE', '').strip().lower() in {'1', 'true', 'yes', 'on'}


def create_app() -> Flask:
    app = Flask(__name__)
    app.json.sort_keys = False
    CORS(app, supports_credentials=True)
    install_request_logging(app)

    @app.before_request
    def select_knowledge_graph() -> Any:
        """Resolve the graph selected by the client before any Neo4j work."""
        if not request.path.startswith('/api/') or request.blueprint == ontology_api.name:
            return None
        if (request.method == 'OPTIONS' or request.path in AUTH_PUBLIC_API_PATHS
                or request.path in {'/api/graphs', '/api/schema', '/api/bert/status'}
                or request.path.startswith('/api/graphs/')):
            return None
        try:
            if request.path == '/api/health' and not default_graph_database():
                return None
            select_request_graph()
        except GraphRegistryError as exc:
            log.warning('graph.selection_failed', exc_info=True)
            return jsonify({'message': str(exc), 'error': str(exc)}), 400
        return None

    @app.before_request
    def authenticate_api_request() -> Any:
        if (
            request.method == 'OPTIONS'
            or not request.path.startswith('/api/')
            or request.path in AUTH_PUBLIC_API_PATHS
            or not editor_api_required()
        ):
            return None

        user = read_auth_user()
        if not user:
            return jsonify({
                'success': False,
                'code': 401,
                'message': '登录已失效，请重新登录。',
                'result': None,
            }), 401

        g.auth_user = user
        if user['role'] != 'editor':
            return jsonify({
                'success': False,
                'code': 403,
                'message': '当前账号没有本体修改权限。',
                'result': None,
            }), 403
        return None

    @app.after_request
    def prevent_api_cache(response: Any) -> Any:
        if request.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.post('/api/auth/login')
    def auth_login() -> Any:
        payload = request.get_json(silent=True) or {}
        username = str(payload.get('username') or '').strip()
        password = str(payload.get('password') or '')
        user = auth_users().get(username)
        if not user or not hmac.compare_digest(password, user['password']):
            return jsonify({
                'success': False,
                'code': 401,
                'message': '用户名或密码错误。',
                'result': None,
            }), 401

        response = jsonify({
            'success': True,
            'code': 200,
            'message': '登录成功。',
            'result': public_auth_user(user),
        })
        response.set_cookie(
            AUTH_COOKIE_NAME,
            create_auth_token(user),
            max_age=AUTH_SESSION_MAX_AGE,
            httponly=True,
            secure=auth_cookie_secure(),
            samesite='Lax',
            path='/',
        )
        return response

    @app.post('/api/auth/logout')
    def auth_logout() -> Any:
        response = jsonify({
            'success': True,
            'code': 200,
            'message': '已退出登录。',
            'result': None,
        })
        response.delete_cookie(AUTH_COOKIE_NAME, path='/')
        return response

    @app.get('/api/auth/me')
    def auth_me() -> Any:
        user = read_auth_user()
        if not user:
            return jsonify({
                'success': False,
                'code': 401,
                'message': '尚未登录。',
                'result': None,
            }), 401
        return jsonify({
            'success': True,
            'code': 200,
            'message': '登录状态有效。',
            'result': public_auth_user(user),
        })

    @app.get('/api/health')
    def health() -> Any:
        database = get_database()
        with get_driver().session(database=database or 'system') as session:
            if database:
                node_count = session.run('MATCH (n) RETURN count(n) AS count').single()['count']
                edge_count = session.run('MATCH ()-[r]->() RETURN count(r) AS count').single()['count']
            else:
                session.run('SHOW DATABASES YIELD name').consume()
                node_count = edge_count = 0
        return jsonify({
            'status': 'ok',
            'uri': get_neo4j_uri(),
            'database': database,
            'nodeCount': node_count,
            'edgeCount': edge_count,
            'llmEnabled': is_llm_query_enabled(),
            'llmBaseUrl': get_llm_base_url(),
            'llmModel': get_llm_model(),
            'bert': bert_diagnostics(load_model=False),
        })

    @app.get('/api/graphs')
    def graphs() -> Any:
        try:
            return jsonify({
                'graphs': list_graph_summaries(),
                'defaultDatabase': default_graph_database(),
            })
        except GraphRegistryError as exc:
            log.exception('graph.list_failed')
            return jsonify({'message': str(exc)}), 503

    @app.post('/api/graphs')
    def create_graph() -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            graph_record = create_registered_graph(
                payload.get('name'),
                payload.get('description', ''),
            )
            log.info('graph.created', extra={'details': {'graph': graph_record['database']}})
            return jsonify({
                'message': '图谱已创建',
                'graph': graph_summary(graph_record),
            }), 201
        except GraphRegistryError as exc:
            log.exception('graph.create_failed')
            return jsonify({'message': str(exc), 'error': str(exc)}), 400

    @app.delete('/api/graphs/<database>')
    def delete_graph(database: str) -> Any:
        try:
            deleted = delete_registered_graph(database)
            FAULT_SEARCH_INDEX_READY.discard(deleted['database'])
            FMEA_SEARCH_INDEX_READY.discard(deleted['database'])
            log.info('graph.deleted', extra={'details': {'graph': deleted['database']}})
            return jsonify({
                'message': '图谱已删除',
                'deletedDatabase': deleted['database'],
                'defaultDatabase': default_graph_database(),
            })
        except GraphRegistryError as exc:
            log.exception('graph.delete_failed')
            return jsonify({'message': str(exc), 'error': str(exc)}), 400

    @app.get('/api/bert/status')
    def bert_status() -> Any:
        load_model = str(request.args.get('load', '')).strip().lower() in {'1', 'true', 'yes'}
        diagnostics = bert_diagnostics(load_model=load_model)
        status_code = 200 if diagnostics.get('ok') else 500
        return jsonify(build_api_envelope(bool(diagnostics.get('ok')), status_code, diagnostics.get('message', ''), diagnostics)), status_code

    @app.get('/api/graph')
    def graph() -> Any:
        return jsonify({'message': 'ok', 'graph': build_graph_payload()})

    @app.post('/api/graph/nodes')
    def create_graph_node() -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            result = create_business_node(payload)
        except ValueError as exc:
            return jsonify(build_api_envelope(False, 400, str(exc), {'graph': build_graph_payload()})), 400
        return jsonify(build_api_envelope(True, 200, '节点已新增', result))

    @app.get('/api/graph/nodes/<path:node_id>')
    def graph_node_edit_details(node_id: str) -> Any:
        try:
            result = editable_graph_node(node_id)
        except ValueError as exc:
            return jsonify(build_api_envelope(False, 400, str(exc), None)), 400
        return jsonify(build_api_envelope(True, 200, 'ok', result))

    @app.patch('/api/graph/nodes/<path:node_id>')
    def update_graph_node(node_id: str) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            result = update_business_node(node_id, payload)
        except ValueError as exc:
            return jsonify(build_api_envelope(False, 400, str(exc), {'graph': build_graph_payload()})), 400
        return jsonify(build_api_envelope(True, 200, '节点已修改', result))

    @app.delete('/api/graph/nodes/<path:node_id>')
    def delete_graph_node(node_id: str) -> Any:
        try:
            result = delete_business_node(node_id)
        except ValueError as exc:
            return jsonify(build_api_envelope(False, 400, str(exc), {'graph': build_graph_payload()})), 400
        return jsonify(build_api_envelope(True, 200, '节点已删除', result))

    @app.post('/api/query')
    def query_fault() -> Any:
        profiler = FaultChainQueryProfiler()
        g.fault_chain_profiler = profiler
        parse_started = time.perf_counter()
        payload = request.get_json(silent=True) or {}
        text = str(payload.get('text', '')).strip()
        profiler.record('parse_input', parse_started, textChars=len(text))
        print(f"[FaultQuery] received text={text!r}", flush=True)

        def respond(envelope: dict[str, Any], status_code: int = 200) -> Any:
            result = envelope.get('result') if isinstance(envelope, dict) else None
            subgraph = result.get('subgraph') if isinstance(result, dict) else None
            node_count = len(subgraph.get('nodes', [])) if isinstance(subgraph, dict) else 0
            edge_count = len(subgraph.get('edges', [])) if isinstance(subgraph, dict) else 0
            serialize_started = time.perf_counter()
            body = app.json.dumps(envelope)
            body_bytes = len(body.encode('utf-8'))
            profiler.record(
                'serialize',
                serialize_started,
                nodes=node_count,
                edges=edge_count,
                bytes=body_bytes,
            )
            profiler.total(status=status_code, nodes=node_count, edges=edge_count, bytes=body_bytes)
            response = app.response_class(body + '\n', status=status_code, mimetype='application/json')
            return response

        if not text:
            return respond(build_api_envelope(False, 400, '请先输入故障现象。', empty_query_result()), 400)

        preferred_node_id = str(payload.get('preferredNodeId') or '').strip()
        try:
            ranked, graph = query_fault_chain_from_neo4j(text, preferred_node_id=preferred_node_id)
        except Exception as exc:
            log.exception('query.failed')
            log_query_backend_strategy(text)
            traceback.print_exception(type(exc), exc, exc.__traceback__)
            message = f'故障链索引查询失败：{exc}'
            return respond(build_api_envelope(False, 500, message, {**empty_query_result(), 'summary': message}), 500)
        if not ranked:
            log_query_backend_strategy(text)
            return respond(build_api_envelope(False, 404, '未匹配到图谱节点', {**empty_query_result(), 'summary': '全文索引未召回与输入问题相关的图谱节点。'}), 404)

        best = ranked[0]
        log_query_backend_strategy(text, best)
        build_started = time.perf_counter()
        top_matches = build_top_matches(text, ranked)
        result = build_query_result_payload(text, best, graph, top_matches)
        subgraph = result.get('subgraph') or {}
        profiler.record(
            'result_parse',
            build_started,
            topMatches=len(top_matches),
            nodes=len(subgraph.get('nodes', [])),
            edges=len(subgraph.get('edges', [])),
        )
        return respond(build_api_envelope(True, 200, '查询成功', result))

    @app.post('/api/query/node')
    def query_fault_node() -> Any:
        payload = request.get_json(silent=True) or {}
        text = str(payload.get('text', '')).strip()
        node_id = str(payload.get('nodeId') or payload.get('id') or '').strip()
        if not node_id:
            return jsonify(build_api_envelope(False, 400, '请选择候选节点。', empty_query_result())), 400

        node, graph = fetch_fault_chain_for_node(node_id, text)
        if not node:
            return jsonify(build_api_envelope(False, 404, '当前图谱中未找到该候选节点，请重新查询。', empty_query_result())), 404

        top_matches = normalize_top_matches_payload(payload.get('topMatches'))
        if not top_matches:
            top_matches = build_top_matches(text, [{**node, 'score': 100}])
        return jsonify(build_api_envelope(True, 200, '候选结果已切换', build_query_result_payload(text, node, graph, top_matches)))

    @app.route('/api/fmea/inference-results', methods=['GET', 'POST'])
    def fmea_inference_results() -> Any:
        items = read_fault_mode_inputs()
        payload = request.get_json(silent=True) if request.method == 'POST' else None
        print(
            f'[FmeaInferenceInput] method={request.method} '
            f'contentType={request.content_type or "none"} '
            f'queryKeys={list(request.args.keys())} jsonType={type(payload).__name__} '
            f'itemCount={len(items)}',
            flush=True,
        )
        if not items:
            app.logger.warning('FMEA 请求没有解析到输入记录，请检查请求方法、Content-Type 和 JSON Body。')
        results = infer_fmea_results(items)
        response = jsonify(build_api_envelope(True, 200, '操作成功', results))
        response.headers['X-Fmea-Inference-Engine'] = FMEA_QUERY_ENGINE
        print(
            f'[FmeaInferenceResponse] status={response.status_code} '
            f'resultCount={len(results)} bytes={len(response.get_data())}',
            flush=True,
        )
        return response

    @app.route('/api/fta/inference-results', methods=['GET', 'POST'])
    def fta_inference_results() -> Any:
        try:
            results = infer_fta_results(read_fault_mode_inputs())
        except Exception:
            app.logger.exception('FTA 查询或故障树生成失败')
            return jsonify(build_api_envelope(
                False, 500, 'FTA 查询或故障树生成失败，请检查服务端日志。', [],
            )), 500
        return jsonify(build_api_envelope(True, 200, '操作成功', results))

    register_fknow_routes(app)
    app.register_blueprint(ontology_api)

    return app


def empty_query_result() -> dict[str, Any]:
    return {
        'nodeId': '', 'activeTab': 'overview', 'title': '等待查询',
        'summary': '输入故障现象后，系统会从 Neo4j 图数据库中查询关联节点与关系。',
        'conclusion': '', 'conclusionMethod': '',
        'checks': [], 'matchedKeywords': [], 'matchedNode': None, 'matchedLabel': None, 'pathNodeIds': [],
        'reasoningSteps': [], 'reasoningEvidence': [], 'topMatches': [],
        'subgraph': {'nodes': [], 'edges': []},
    }


def build_query_result_payload(
    query_text: str,
    node: dict[str, Any],
    graph: dict[str, list[dict[str, Any]]],
    top_matches: list[dict[str, Any]],
) -> dict[str, Any]:
    subgraph = node.get('faultChainSubgraph') or expand_fault_chain_subgraph(node, graph)
    related = collect_related_from_subgraph(node['id'], subgraph)
    reasoning = build_full_chain_reasoning(query_text, node, graph, related, subgraph)
    conclusion = build_fault_chain_conclusion(query_text, node, subgraph)
    active_tab = 'layer' if node['type'] in {'impact', 'condition'} else 'path'
    payload_subgraph = {
        'nodes': subgraph['nodes'],
        'edges': subgraph['edges'],
    }
    for key in ('primaryFaultNodeId', 'primaryChainNodeIds', 'focusCauseNodeIds', 'directFaultNodeIds'):
        if key in subgraph:
            payload_subgraph[key] = subgraph[key]
    return {
        'nodeId': node['id'],
        'activeTab': active_tab,
        'title': f"命中图谱节点：{node['name']}",
        'summary': reasoning['summary'],
        'conclusion': conclusion['text'],
        'conclusionMethod': conclusion['method'],
        'checks': reasoning['checks'],
        'matchedKeywords': matched_terms(query_text, node),
        'matchedNode': node['name'],
        'matchedLabel': node['label'],
        'topMatches': top_matches,
        'pathNodeIds': reasoning['pathNodeIds'],
        'reasoningSteps': reasoning['steps'],
        'reasoningEvidence': reasoning['evidence'],
        'subgraph': payload_subgraph,
    }


def normalize_top_matches_payload(raw_matches: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_matches, list):
        return []

    matches: list[dict[str, Any]] = []
    for raw_match in raw_matches[:FAULT_TOP_MATCH_LIMIT]:
        if not isinstance(raw_match, dict):
            continue
        node_id = str(raw_match.get('id') or '').strip()
        name = str(raw_match.get('name') or '').strip()
        if not node_id or not name:
            continue
        matches.append({
            'id': node_id,
            'name': name,
            'level': str(raw_match.get('level') or ''),
            'owner': str(raw_match.get('owner') or ''),
            'score': max(1, min(100, float(raw_match.get('score') or 0))),
            'confidence': max(1, min(100, float(raw_match.get('confidence') or 0))),
            'matchedKeywords': raw_match.get('matchedKeywords') if isinstance(raw_match.get('matchedKeywords'), list) else [],
        })
    matches.sort(key=lambda match: -match['confidence'])
    for rank, match in enumerate(matches, start=1):
        match['rank'] = rank
    return matches


def proxy_plm_reasoning_request(url_env_key: str) -> Any:
    upstream_url = os.environ.get(url_env_key, '').strip()
    if not upstream_url:
        return jsonify(build_api_envelope(
            success=False,
            code=500,
            message=f'未配置上游接口地址：{url_env_key}',
            result=[],
        )), 500

    try:
        upstream_data, status_code = call_upstream_json(upstream_url)
    except RuntimeError as exc:
        return jsonify(build_api_envelope(
            success=False,
            code=403,
            message=str(exc),
            result=[],
        )), 403
    except urlerror.HTTPError as exc:
        log.exception('upstream.http_failed', extra={'details': {'status': exc.code}})
        error_body = read_error_body(exc)
        return jsonify(build_api_envelope(
            success=False,
            code=exc.code,
            message=error_body.get('message') or f'上游接口返回错误：{exc.code}',
            result=error_body.get('result', []),
            token=error_body.get('token'),
            notify_icon=error_body.get('notifyIcon'),
        )), exc.code
    except urlerror.URLError as exc:
        log.exception('upstream.connection_failed')
        return jsonify(build_api_envelope(
            success=False,
            code=502,
            message=f'无法连接上游接口：{exc.reason}',
            result=[],
        )), 502
    except TimeoutError:
        log.exception('upstream.timeout')
        return jsonify(build_api_envelope(False, 504, '上游接口请求超时', [])), 504
    except Exception as exc:
        log.exception('upstream.failed')
        return jsonify(build_api_envelope(False, 500, f'调用上游接口失败：{exc}', [])), 500

    envelope = normalize_api_envelope(upstream_data, status_code)
    return jsonify(envelope), status_code if status_code >= 400 else 200


def call_upstream_json(upstream_url: str) -> tuple[Any, int]:
    if not url_allowed_in_offline(upstream_url):
        raise RuntimeError(f'离线模式禁止访问公网接口：{upstream_url}')

    method = request.method
    url = append_query_string(upstream_url, request.query_string.decode('utf-8'))
    headers = build_upstream_headers()
    body: bytes | None = None

    if method == 'POST':
        payload = request.get_json(silent=True)
        body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'

    timeout = float(os.environ.get('PLM_REASONING_TIMEOUT', '15'))
    upstream_request = urlrequest.Request(url, data=body, headers=headers, method=method)
    with urlrequest.urlopen(upstream_request, timeout=timeout) as response:
        response_body = response.read().decode('utf-8')
        data = json.loads(response_body) if response_body.strip() else {}
        return data, response.status


def append_query_string(url: str, query_string: str) -> str:
    if not query_string:
        return url

    separator = '&' if urlparse.urlsplit(url).query else '?'
    return f'{url}{separator}{query_string}'


def build_upstream_headers() -> dict[str, str]:
    headers = {'Accept': 'application/json'}
    auth_header = request.headers.get('Authorization', '').strip()
    if auth_header:
        headers['Authorization'] = auth_header

    token = os.environ.get('PLM_REASONING_TOKEN', '').strip()
    if token and 'Authorization' not in headers:
        headers['Authorization'] = f'Bearer {token}'

    return headers


def read_error_body(exc: urlerror.HTTPError) -> dict[str, Any]:
    try:
        raw_body = exc.read().decode('utf-8')
        data = json.loads(raw_body) if raw_body.strip() else {}
        return data if isinstance(data, dict) else {'result': data}
    except Exception:
        return {}


def normalize_api_envelope(data: Any, fallback_code: int = 200) -> dict[str, Any]:
    if isinstance(data, dict) and {'success', 'code', 'message', 'result'} <= data.keys():
        return {
            'success': bool(data.get('success')),
            'code': data.get('code') or fallback_code,
            'message': data.get('message') or '',
            'result': data.get('result') if data.get('result') is not None else [],
            'token': data.get('token'),
            'notifyIcon': data.get('notifyIcon'),
        }

    return build_api_envelope(True, fallback_code, '操作成功', data if data is not None else [])


def build_api_envelope(
    success: bool,
    code: int,
    message: str,
    result: Any,
    token: Any = None,
    notify_icon: Any = None,
) -> dict[str, Any]:
    return {
        'success': success,
        'code': code,
        'message': message,
        'result': result,
        'token': token,
        'notifyIcon': notify_icon,
    }


def first_value(props: dict[str, Any], *keys: str) -> Any:
    return next((props[key] for key in keys if text_value(props.get(key))), None)


def text_value(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, list):
        return '；'.join(filter(None, map(text_value, value)))
    return str(value).strip()


def ensure_fmea_search_index() -> None:
    """Build a scoped index once; index native properties without a graph-wide backfill."""
    database = get_database()
    if database in FMEA_SEARCH_INDEX_READY:
        return
    with FMEA_SEARCH_INDEX_LOCK:
        if database in FMEA_SEARCH_INDEX_READY:
            return
        labels = '|'.join(quote_cypher_identifier(label) for label in sorted(FMEA_ENTITY_LABELS | FMEA_FAULT_LABELS))
        properties = ', '.join(
            'node.' + quote_cypher_identifier(field)
            for field in ('name', 'searchText', 'owner', 'productName', '产品名称',
                          'alias', 'aliases', 'rawText', 'raw_text', 'key', 'description')
        )
        query = (
            f'CREATE FULLTEXT INDEX {quote_cypher_identifier(FMEA_SEARCH_INDEX_NAME)} IF NOT EXISTS '
            f'FOR (node:{labels}) ON EACH [{properties}]'
        )
        with get_driver().session(database=database) as session:
            session.run(query).consume()
            session.run('CALL db.awaitIndexes($timeout)', timeout=30).consume()
        FMEA_SEARCH_INDEX_READY.add(database)


def fetch_fmea_context(session: Any, matched_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read only matched owners/faults, their neighbors and separate attribute values."""
    config = fault_query_config()
    node_map: dict[str, dict[str, Any]] = {}
    edge_map: dict[tuple[str, str, str], dict[str, Any]] = {}

    def read_neighbors(node_ids: set[str], relation_types: list[str] | None = None, *, value_only: bool = False) -> None:
        if not node_ids:
            return
        rows = session.run(
            FMEA_NEIGHBORS_QUERY,
            nodeIds=sorted(node_ids), relationTypes=relation_types,
            valueOnly=value_only, valueLabels=config['semanticRoles']['attribute_value'],
        ).data()
        for row in rows:
            for key in ('node', 'neighbor'):
                node = row.get(key)
                if node:
                    node_map[node['id']] = node
            edge = row.get('edge')
            if edge:
                edge_map[(edge['source'], edge['relation'], edge['target'])] = edge

    fault_relations = sorted({
        'HAS_FAILURE_MODE', *RELATION_TYPE_ALIASES.get('HAS_FAILURE_MODE', ()),
        *config['relationGroups']['fault_link'],
    })
    read_neighbors({matched_id}, fault_relations)
    matched = node_map.get(matched_id)
    if not matched:
        return [], []
    if FMEA_ENTITY_LABELS.intersection(matched['labels']):
        owner_ids = {matched_id}
        selected_fault_ids: set[str] = set()
    elif FMEA_FAULT_LABELS.intersection(matched['labels']):
        owner_ids = {node_id for node_id, node in node_map.items() if FMEA_ENTITY_LABELS.intersection(node['labels'])}
        selected_fault_ids = {matched_id}
        read_neighbors(owner_ids, fault_relations)
    else:
        return [], []
    selected_fault_ids.update(
        node_id for node_id, node in node_map.items()
        if FMEA_FAULT_LABELS.intersection(node['labels'])
    )
    # Retrieve complete business fields in one batch, including incoming causes.
    core_ids = owner_ids | selected_fault_ids
    read_neighbors(core_ids)
    # A sibling fault can belong to another object too; retain its field fallback.
    extra_owner_ids: set[str] = set()
    for edge in edge_map.values():
        if (normalize_relation_type(edge['relation']) != 'HAS_FAILURE_MODE'
                and edge['relation'] not in config['relationGroups']['fault_link']):
            continue
        for fault_id, owner_id in ((edge['source'], edge['target']), (edge['target'], edge['source'])):
            owner = node_map.get(owner_id)
            if fault_id in selected_fault_ids and owner and FMEA_ENTITY_LABELS.intersection(owner['labels']):
                extra_owner_ids.add(owner_id)
    extra_owner_ids -= owner_ids
    if extra_owner_ids and matched_id not in owner_ids:
        read_neighbors(extra_owner_ids)
    value_relations = sorted({'HAS', *RELATION_TYPE_ALIASES.get('HAS', ())})
    read_neighbors(set(node_map) - core_ids - extra_owner_ids, value_relations, value_only=True)
    return list(node_map.values()), list(edge_map.values())


def query_fmea_records_from_neo4j(text: str) -> list[dict[str, Any]]:
    """Reuse the original indexed fault-chain matcher; only adapt its best match to FMEA."""
    started = time.perf_counter()
    ranked, _ = query_fault_chain_from_neo4j(text, fmea_only=True)
    matched_at = time.perf_counter()
    if not ranked:
        return []
    database = get_database()
    with get_driver().session(database=database) as session:
        nodes, edges = fetch_fmea_context(session, ranked[0]['id'])
    records = build_fmea_records(ranked[0]['id'], nodes, edges, normalize_relation_type)
    print(
        f'[FmeaGraphQuery] engine={FMEA_QUERY_ENGINE} nodes={len(nodes)} edges={len(edges)} '
        f'matchMs={(matched_at - started) * 1000:.1f} '
        f'fieldsMs={(time.perf_counter() - matched_at) * 1000:.1f}',
        flush=True,
    )
    return records


def build_fmea_records(
    best_id: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    normalize_relation_type: Callable[[str], str],
) -> list[dict[str, Any]]:
    config = fault_query_config()
    node_map = {node['id']: node for node in nodes}
    entity_ids = {node['id'] for node in nodes if FMEA_ENTITY_LABELS.intersection(node['labels'])}
    eligible_fault_ids = {node['id'] for node in nodes if FMEA_FAULT_LABELS.intersection(node['labels'])}
    eligible_ids = entity_ids | eligible_fault_ids
    if best_id not in eligible_ids:
        return []
    fault_labels = set(config['semanticRoles']['fault_mode'])
    fault_ids = {
        node['id'] for node in nodes
        if fault_labels.intersection(node['labels']) or first_value(node['props'], 'faultMode', '故障模式')
    }
    neighbors: dict[str, list[tuple[str, str]]] = defaultdict(list)
    causes_by_target: dict[str, set[str]] = defaultdict(set)
    support_labels = {
        **FMEA_ATTRIBUTE_LABELS,
        **{label: 'function' for label in config['semanticRoles']['function']},
        **{label: 'countermeasures' for label in config['semanticRoles']['measure']},
    }
    faults_by_owner: dict[str, set[str]] = defaultdict(set)
    owners_by_fault: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        source, target = edge['source'], edge['target']
        if source not in node_map or target not in node_map:
            continue
        raw_relation = edge['relation']
        relation = normalize_relation_type(raw_relation)
        neighbors[source].append((relation, target))
        neighbors[target].append((relation, source))
        if relation == 'LEADS_TO' or raw_relation in config['relationGroups']['causal_link']:
            causes_by_target[target].add(source)
        if relation == 'HAS_FAILURE_MODE' or raw_relation in config['relationGroups']['fault_link']:
            if source in eligible_fault_ids and target in entity_ids:
                source, target = target, source
            if source in entity_ids and target in eligible_fault_ids:
                faults_by_owner[source].add(target)
                owners_by_fault[target].add(source)

    selected: set[str] = set(faults_by_owner.get(best_id, ()))
    if best_id in eligible_fault_ids:
        for owner_id in owners_by_fault.get(best_id, ()):
            selected.update(faults_by_owner[owner_id])
        selected.add(best_id)
    if not selected:
        selected.add(best_id)

    support_cache: dict[str, dict[str, Any]] = {}

    def stored_fields(node_id: str) -> dict[str, Any]:
        if node_id in support_cache:
            return support_cache[node_id]
        props = node_map[node_id]['props']
        values = {field: first_value(props, *aliases) for field, aliases in FMEA_FIELD_ALIASES.items()}
        linked: dict[str, list[str]] = defaultdict(list)
        for relation, neighbor_id in neighbors[node_id]:
            neighbor = node_map[neighbor_id]
            field = FMEA_RELATION_FIELDS.get(relation)
            if relation == 'HAS':
                field = next((support_labels[label] for label in neighbor['labels'] if label in support_labels), None)
                field = field or FMEA_ATTRIBUTE_LABELS.get(text_value(neighbor['props'].get('name')))
            if relation in config['relationGroups']['measure_link']:
                field = 'countermeasures'
            if not field or (neighbor_id in fault_ids and field != 'faultReason'):
                continue
            # Attribute nodes can point to separate value nodes via HAS/有.
            attribute_values = [
                node_map[value_id]['props'] for value_relation, value_id in neighbors[neighbor_id]
                if value_relation == 'HAS' and value_id != node_id
                and set(node_map[value_id]['labels']).intersection(config['semanticRoles']['attribute_value'])
            ]
            for value_props in attribute_values or [neighbor['props']]:
                if (
                    relation == 'HAS' and value_props is neighbor['props']
                    and text_value(value_props.get('name')) in FMEA_ATTRIBUTE_LABELS
                    and first_value(value_props, 'value_list', 'value') is None
                ):
                    continue
                value = text_value(first_value(value_props, 'value_list', 'value', 'name'))
                if value and value not in linked[field]:
                    linked[field].append(value)
        for field, value_list in linked.items():
            if not text_value(values.get(field)):
                values[field] = '；'.join(value_list)
        if not text_value(values.get('faultReason')):
            # A -> B means A is a cause of B; outgoing effects are not causes.
            causes = [
                text_value(node_map[cause_id]['props'].get('name'))
                for cause_id in sorted(causes_by_target.get(node_id, ()))
            ]
            values['faultReason'] = '；'.join(dict.fromkeys(cause for cause in causes if cause)) or None
        support_cache[node_id] = values
        return values

    records = []
    for fault_id in sorted(selected):
        node = node_map[fault_id]
        props = node['props']
        owner_ids = sorted(owners_by_fault.get(fault_id, ()))
        # An explicitly matched object disambiguates faults shared by several objects.
        if best_id in owner_ids:
            owner_ids = [best_id]
        fields = dict(stored_fields(fault_id))
        for field in FMEA_FIELD_ALIASES:
            if text_value(fields.get(field)):
                continue
            owner_values = [text_value(stored_fields(owner_id).get(field)) for owner_id in owner_ids]
            if field == 'productName':
                owner_values = [text_value(first_value(node_map[owner_id]['props'], *FMEA_FIELD_ALIASES['productName'], 'name')) for owner_id in owner_ids]
            fields[field] = '；'.join(dict.fromkeys(value for value in owner_values if value)) or None
        records.append({
            'id': text_value(props.get('id')) or fault_id,
            'faultMode': first_value(props, 'faultMode', '故障模式') or (props.get('name') if fault_id in fault_ids else None),
            'countermeasures': fields.get('countermeasures'),
            '_properties': {**props, **fields},
        })
    print(f'[FmeaGraphQuery] matchedName={node_map[best_id]["props"].get("name")!r} resultCount={len(records)}', flush=True)
    return records


def read_fault_mode_inputs() -> list[dict[str, Any]]:
    if request.method == 'GET':
        return read_fault_mode_inputs_from_query()

    payload = request.get_json(silent=True)
    if isinstance(payload, list):
        return normalize_fault_mode_items(payload)
    if isinstance(payload, dict):
        for key in ('result', 'faultModes', 'items', 'data'):
            value = payload.get(key)
            if isinstance(value, list):
                return normalize_fault_mode_items(value)
        return [payload]
    return []


def read_fault_mode_inputs_from_query() -> list[dict[str, Any]]:
    for key in ('items', 'data', 'faultModes', 'result'):
        if key in request.args:
            return parse_query_json_list(key)

    fields = ('id', 'text', 'faultMode', 'name', *FMEA_FIELD_ALIASES)
    values_by_field = {field: request.args.getlist(field) for field in fields}
    item_count = max((len(values) for values in values_by_field.values()), default=0)
    items: list[dict[str, Any]] = []
    for index in range(max(1, item_count)):
        item = {
            field: values[index].strip()
            for field, values in values_by_field.items()
            if index < len(values) and values[index].strip()
        }
        items.append(item)
    return items


def parse_query_json_list(key: str) -> list[dict[str, Any]]:
    raw_value = request.args.get(key)
    if not raw_value:
        return []
    try:
        value = json.loads(raw_value)
    except json.JSONDecodeError:
        return normalize_fault_mode_items(request.args.getlist(key))
    if isinstance(value, list):
        return normalize_fault_mode_items(value)
    return []


def normalize_fault_mode_items(values: list[Any]) -> list[dict[str, Any]]:
    return [item if isinstance(item, dict) else {'faultMode': text_value(item)} for item in values]


def inference_description(item: dict[str, Any]) -> str:
    return text_value(first_value(item, 'text', 'faultMode', 'name'))


def build_inference_text(item: dict[str, Any]) -> str:
    """Keep product/function context alongside the first nonempty query value."""
    parts = [text_value(item.get('productName')), text_value(item.get('function')), inference_description(item)]
    return ' '.join(dict.fromkeys(part for part in parts if part))


def fmea_single_point_value(value: Any) -> str | None:
    """Emit A/B/null; conflicting or unsupported stored values stay unknown."""
    codes: set[str] = set()
    for part in re.split(r'[；;、/,|]+', text_value(value)):
        part = part.strip().upper()
        if not part:
            continue
        if part in ('A', '是'):
            codes.add('A')
        elif part in ('B', '否'):
            codes.add('B')
        else:
            return None
    return next(iter(codes)) if len(codes) == 1 else None


def build_fmea_result(item: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """Return only the ten PLM fields, preferring caller values except for the matched fault."""
    props = record.get('_properties') or {}

    def field_value(field: str) -> str | None:
        return (
            text_value(item.get(field))
            or text_value(record.get(field))
            or text_value(first_value(props, *FMEA_FIELD_ALIASES[field]))
            or None
        )

    return {
        'id': text_value(item.get('id')) or text_value(record.get('id')),
        'productName': field_value('productName'),
        'function': field_value('function'),
        'faultMode': (
            text_value(record.get('faultMode')) or text_value(item.get('faultMode'))
            or inference_description(item) or None
        ),
        'faultReason': field_value('faultReason'),
        'countermeasures': field_value('countermeasures'),
        'taskPhase': field_value('taskPhase'),
        'singlePoint': fmea_single_point_value(field_value('singlePoint')),
        'severityCategory': field_value('severityCategory'),
        'occurrenceRating': field_value('occurrenceRating'),
    }


def fta_causal_relation_types() -> set[str]:
    return {
        'LEADS_TO', *RELATION_TYPE_ALIASES['LEADS_TO'],
        *fault_query_config()['relationGroups']['causal_link'],
    }


def fta_event_anchor_ids(graph: dict[str, Any], matched_id: str) -> set[str]:
    events = {
        str(node['id']) for node in graph.get('nodes', [])
        if semantic_role_for_node(node) in {'fault_mode', 'phenomenon'}
    }
    if matched_id in events:
        return {matched_id}
    # An entity supplies fault anchors, not a fabricated causal parent.
    anchors: set[str] = set()
    for edge in graph.get('edges', []):
        if relation_group_for_edge(edge) != 'fault_link':
            continue
        source, target = str(edge['from']), str(edge['to'])
        neighbor = target if source == matched_id else source if target == matched_id else ''
        if neighbor in events:
            anchors.add(neighbor)
    return anchors


def fetch_fta_causal_graph(
    session: Any, graph: dict[str, Any], matched_id: str,
) -> dict[str, Any]:
    """Load both causes and effects in bounded batches without selecting one branch."""
    anchors = fta_event_anchor_ids(graph, matched_id)
    if not anchors:
        return {'nodes': graph['nodes'], 'edges': []}
    config = fault_query_config()
    limits = config['limits']
    max_nodes, max_edges = int(limits['maxResultNodes']), int(limits['maxResultEdges'])
    event_labels = sorted({
        *config['semanticRoles']['fault_mode'], *config['semanticRoles']['phenomenon'],
    })
    nodes = {str(node['id']): node for node in graph['nodes']
             if str(node['id']) in anchors | {matched_id}}
    edges = {
        (str(edge['from']), str(edge['to']), 'fault_link'): edge
        for edge in graph['edges']
        if relation_group_for_edge(edge) == 'fault_link'
        and str(edge['from']) in nodes and str(edge['to']) in nodes
    }
    query = '''
        UNWIND $nodeIds AS nodeId
        MATCH (node) WHERE elementId(node) = nodeId
        MATCH (node)-[rel]-(neighbor)
        WHERE type(rel) IN $relationTypes
          AND any(label IN labels(neighbor) WHERE label IN $eventLabels)
        RETURN elementId(neighbor) AS id,
               head([label IN labels(neighbor) WHERE label IN $eventLabels]) AS label,
               properties(neighbor) AS props,
               elementId(startNode(rel)) AS source,
               type(rel) AS relation,
               elementId(endNode(rel)) AS target
        LIMIT $rowLimit
    '''
    expanded: set[str] = set()
    frontier = anchors
    for _ in range(max(1, min(5, int(limits['maxDepth'])))):
        if not frontier:
            break
        rows = session.run(
            query, nodeIds=sorted(frontier), relationTypes=sorted(fta_causal_relation_types()),
            eventLabels=event_labels, rowLimit=max_edges * 2 + 1,
        ).data()
        if len(rows) >= max_edges * 2 + 1:
            raise ValueError('FTA 因果关系超过读取上限，请缩小查询范围或调整查询限制。')
        expanded.update(frontier)
        frontier = set()
        for row in rows:
            neighbor_id = str(row['id'])
            if neighbor_id not in nodes:
                nodes[neighbor_id] = build_node_view(row)
            edge = build_edge_view(row)
            edges[(str(edge['from']), str(edge['to']), 'causal_link')] = edge
            if neighbor_id not in expanded:
                frontier.add(neighbor_id)
        if len(nodes) > max_nodes or len(edges) > max_edges:
            raise ValueError('FTA 因果子图超过节点或关系上限，请缩小查询范围或调整查询限制。')
    return {'nodes': list(nodes.values()), 'edges': list(edges.values())}


def build_fta_trees(
    item: dict[str, Any], reasoning: dict[str, Any], next_id: Callable[[], str],
) -> list[dict[str, Any]]:
    """Render top events with incoming causes; every tree edge must exist in the graph."""
    graph = reasoning.get('subgraph') or {'nodes': [], 'edges': []}
    matched_id = text_value(reasoning.get('nodeId'))
    nodes = {
        str(node['id']): node for node in graph['nodes']
        if semantic_role_for_node(node) in {'fault_mode', 'phenomenon'}
    }
    anchors = fta_event_anchor_ids(graph, matched_id)
    if not anchors:
        name = inference_description(item)
        return [build_fta_node(next_id(), '0', name, text_value(item.get('id')), None, False)]

    incoming: dict[str, set[str]] = defaultdict(set)
    outgoing: dict[str, set[str]] = defaultdict(set)
    causal_types = fta_causal_relation_types()
    for edge in graph['edges']:
        source, target = str(edge['from']), str(edge['to'])
        relation = edge.get('rawRelationType') or edge.get('relationType') or edge.get('label')
        if source not in nodes or target not in nodes or relation not in causal_types:
            continue
        incoming[target].add(source)
        outgoing[source].add(target)

    def reachable(start_ids: set[str], adjacency: dict[str, set[str]]) -> set[str]:
        visited = set(start_ids)
        queue = deque(sorted(start_ids))
        while queue:
            for neighbor in sorted(adjacency.get(queue.popleft(), set()) - visited):
                visited.add(neighbor)
                queue.append(neighbor)
        return visited

    def event_order(node_id: str) -> tuple[str, str]:
        return text_value(nodes[node_id].get('name')), node_id

    # Choose each terminal strongly connected component. A cyclic component
    # has no natural top event, so use its matched anchor or a stable member.
    remaining = reachable(anchors, outgoing)
    roots: list[str] = []
    while remaining:
        seed = min(remaining, key=event_order)
        component = reachable({seed}, outgoing) & reachable({seed}, incoming)
        remaining -= component
        if not any(outgoing.get(node_id, set()) - component for node_id in component):
            roots.append(min(component & anchors or component, key=event_order))

    rendered = 0
    cycle_edges: set[tuple[str, str]] = set()
    node_limit = max(1, int(fault_query_config()['limits']['maxResultNodes']))

    def render(node_id: str, parent: dict[str, Any] | None, ancestors: set[str]) -> dict[str, Any]:
        nonlocal rendered
        rendered += 1
        if rendered > node_limit:
            raise ValueError('FTA 故障树展开超过节点上限，请缩小查询范围或调整 FAULT_QUERY_MAX_RESULT_NODES。')
        result = build_fta_node(
            next_id(), parent['id'] if parent else '0', text_value(nodes[node_id].get('name')),
            node_id, parent['fmeaId'] if parent else None, node_id in anchors,
        )
        path = ancestors | {node_id}
        children = []
        for cause_id in sorted(incoming.get(node_id, set()), key=event_order):
            if cause_id in path:
                cycle_edges.add((cause_id, node_id))
                continue
            # Use a per-path visited set: a shared cause belongs under each effect.
            children.append(render(cause_id, result, path))
        result['children'] = children or None
        return result

    trees = [render(root, None, set()) for root in sorted(roots, key=event_order)]
    if cycle_edges:
        current_app.logger.warning('FTA 因果图含环路，已截断 %s 条循环边。', len(cycle_edges))
    return trees


def build_fta_node(node_id: str, parent_id: str | int, name: str, fmea_id: Any, fmea_parent_id: Any, selected: bool) -> dict[str, Any]:
    return {
        'Rect': {},
        'Results': {},
        'children': None,
        'count': '1',
        'faultMode': None,
        'fmeaId': fmea_id,
        'fmeaParentId': fmea_parent_id,
        'id': node_id,
        'lamda': None,
        'name': name,
        'parentId': parent_id,
        'rmaSTSLibraryVos': None,
        'selected': selected,
        'type': 'Or',
    }


def infer_fmea_results(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in items:
        text = build_inference_text(item)
        records: list[dict[str, Any]] = []
        if text:
            try:
                records = query_fmea_records_from_neo4j(text)
            except Exception:
                # Preserve the original endpoint's fallback response contract.
                current_app.logger.exception('FMEA 索引查询失败')
        print(
            f'[FmeaInference] engine={FMEA_QUERY_ENGINE} textChars={len(text)} '
            f'recordCount={len(records)}',
            flush=True,
        )
        results.extend(build_fmea_result(item, record) for record in records or [{}])
    return results


def infer_fta_results(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    sequence = 0

    def next_id() -> str:
        nonlocal sequence
        sequence += 1
        return str(sequence)

    for item in items:
        results.extend(build_fta_trees(item, run_local_reasoning(item), next_id))
    return results


def run_local_reasoning(item: dict[str, Any]) -> dict[str, Any]:
    text = build_inference_text(item)
    if not text:
        return empty_query_result()

    ranked, graph = query_fault_chain_from_neo4j(text, for_fta=True)
    if not ranked:
        return {**empty_query_result(), 'summary': '未在知识图谱中匹配到相关节点。'}

    best = ranked[0]
    return {
        'nodeId': best['id'],
        'matchedNode': best['name'],
        'subgraph': graph,
    }


def get_driver():
    return _cached_driver(get_neo4j_uri())


@lru_cache(maxsize=1)
def _cached_driver(uri: str):
    return GraphDatabase.driver(uri, auth=(get_neo4j_username(), get_neo4j_password()))


def get_database() -> str | None:
    try:
        return request_graph_database()
    except GraphRegistryError:
        if os.environ.get('NEO4J_INSTANCE', '').strip():
            return None
        database = os.environ.get('NEO4J_DATABASE', '').strip()
        return database or None


def quote_cypher_identifier(identifier: str) -> str:
    clean = str(identifier or '').strip()
    if not clean:
        raise ValueError('Neo4j 标签或关系类型不能为空。')
    return f'`{clean.replace("`", "``")}`'


def normalize_relation_type(raw_relation: str) -> str:
    raw = str(raw_relation or '').strip()
    if not raw:
        return ''
    for canonical, aliases in RELATION_TYPE_ALIASES.items():
        if raw == canonical or any(alias and alias in raw for alias in aliases):
            return canonical
    return raw


def ensure_fault_attribute_nodes_from_properties() -> None:
    """Materialize legacy fault properties into attribute nodes without losing old data."""
    with ATTRIBUTE_MATERIALIZE_LOCK:
        for attempt in range(3):
            try:
                ensure_fault_attribute_nodes_from_properties_once()
                return
            except TransientError as exc:
                is_deadlock = getattr(exc, 'code', '') == 'Neo.TransientError.Transaction.DeadlockDetected' or 'DeadlockDetected' in str(exc)
                if not is_deadlock or attempt == 2:
                    raise
                time.sleep(0.15 * (attempt + 1))


def ensure_fault_attribute_nodes_from_properties_once() -> None:
    with get_driver().session(database=get_database()) as session:
        records = session.run(
            '''
            MATCH (fault)
            WHERE any(label IN labels(fault) WHERE label IN ['单机级故障模式', 'UnitFailureMode'])
              AND fault.ontology_type_id IS NULL
            RETURN elementId(fault) AS id, properties(fault) AS props
            '''
        ).data()

        for record in records:
            fault_id = record['id']
            props = record.get('props') or {}
            fault_identity = str(props.get('id') or fault_id).strip()
            for spec in RELATION_OPERATION_SPECS.values():
                values = normalize_property_values(props.get(spec['label']))
                if not values:
                    continue
                node_label = quote_cypher_identifier(spec['node_label'])
                relation_type = quote_cypher_identifier(spec['label'])
                combined_name = ' / '.join(values)
                combined_key = f'{spec["node_label"]}:{fault_identity}:{spec["label"]}'
                session.run(
                    f'''
                    MATCH (fault)
                    WHERE elementId(fault) = $faultId
                    OPTIONAL MATCH (fault)-[oldRel:{relation_type}]->(oldNode)
                    DELETE oldRel
                    WITH fault, collect(oldNode) AS oldNodes
                    MERGE (attribute:{node_label} {{key: $combinedKey}})
                      ON CREATE SET attribute.source_type = coalesce(fault.source_type, 'legacy_property'),
                                    attribute.generated_from = 'fault_property'
                    SET attribute.name = $combinedName,
                        attribute.value_list = $values,
                        attribute.searchText = $searchText,
                        attribute.updated_at = datetime()
                    MERGE (fault)-[rel:{relation_type}]->(attribute)
                      ON CREATE SET rel.generated_from = 'fault_property'
                    WITH oldNodes
                    UNWIND oldNodes AS oldNode
                    WITH oldNode
                    WHERE oldNode IS NOT NULL
                      AND oldNode.generated_from = 'fault_property'
                      AND NOT EXISTS {{ MATCH (oldNode)--() }}
                    DETACH DELETE oldNode
                    ''',
                    faultId=fault_id,
                    combinedKey=combined_key,
                    combinedName=combined_name,
                    values=values,
                    searchText=build_search_text(
                        {'name': combined_name, 'value_list': values},
                        spec['node_label'],
                    ),
                ).consume()


def fetch_graph_from_neo4j(*, materialize_attributes: bool = True) -> dict[str, list[dict[str, Any]]]:
    fetch_started = time.perf_counter()
    materialize_started = time.perf_counter()
    if materialize_attributes:
        ensure_fault_attribute_nodes_from_properties()
    record_fault_chain_step('neo4j_materialize_attributes', materialize_started)
    node_query = 'MATCH (n) RETURN elementId(n) AS id, labels(n)[0] AS label, properties(n) AS props ORDER BY label, coalesce(n.owner, ""), coalesce(n.name, "")'
    edge_query = (
        'MATCH (a)-[r]->(b) RETURN elementId(a) AS source, type(r) AS relation, '
        'elementId(b) AS target, r.ontology_relation_id AS ontologyRelationId ORDER BY relation'
    )
    with get_driver().session(database=get_database()) as session:
        node_query_started = time.perf_counter()
        node_records = session.run(node_query).data()
        node_query_cost = (time.perf_counter() - node_query_started) * 1000
        record_fault_chain_step('neo4j_nodes', node_query_started, records=len(node_records))
        edge_query_started = time.perf_counter()
        edge_records = session.run(edge_query).data()
        edge_query_cost = (time.perf_counter() - edge_query_started) * 1000
        record_fault_chain_step('neo4j_edges', edge_query_started, records=len(edge_records))
        explain_slow_neo4j_query(session, 'nodes', node_query, node_query_cost)
        explain_slow_neo4j_query(session, 'edges', edge_query, edge_query_cost)
    parse_started = time.perf_counter()
    nodes = []
    for record in node_records:
        if is_ontology_placeholder_record(record):
            continue
        nodes.append(build_node_view(record))
    nodes_by_id = {node['id']: node for node in nodes}
    edges = [
        build_edge_view(record, nodes_by_id)
        for record in edge_records
        if record.get('source') in nodes_by_id and record.get('target') in nodes_by_id
    ]
    record_fault_chain_step('graph_record_parse', parse_started, nodes=len(nodes), edges=len(edges))
    record_fault_chain_step('neo4j_fetch', fetch_started, nodes=len(nodes), edges=len(edges))
    return {'nodes': nodes, 'edges': edges}


def explain_slow_neo4j_query(session: Any, name: str, query: str, cost_ms: float) -> None:
    threshold_ms = float(os.environ.get('FAULT_QUERY_NEO4J_EXPLAIN_THRESHOLD_MS', '500'))
    if cost_ms < threshold_ms:
        return
    try:
        summary = session.run(f'EXPLAIN {query}').consume()
        print(
            f"[FaultChainQuery][Neo4jExplain] query={name} cost={cost_ms:.1f}ms "
            f"plan={summary.plan}",
            flush=True,
        )
    except Exception as exc:
        print(
            f"[FaultChainQuery][Neo4jExplain] query={name} cost={cost_ms:.1f}ms error={exc}",
            flush=True,
        )


def is_ontology_placeholder_record(record: dict[str, Any]) -> bool:
    label = str(record.get('label') or '').strip()
    props = record.get('props') or {}
    if props.get('ontology_type_id') or props.get('created_from') == 'manual_ontology':
        return False
    name = str(props.get('name') or props.get('owner') or label).strip()
    owner = str(props.get('owner') or '').strip()
    raw_text = str(props.get('raw_text') or '').strip()
    key = str(props.get('key') or '').strip()
    return (
        not owner
        and not raw_text
        and not key
        and name in ONTOLOGY_PLACEHOLDER_NODE_NAMES
        and (name == label or label in ONTOLOGY_PLACEHOLDER_NODE_NAMES)
    )


def read_graph_version_records(database: str) -> list[dict[str, Any]]:
    try:
        return list_triple_versions(history_path=graph_version_history_path(database))
    except (OSError, ValueError) as exc:
        print(f"[KGVersion] current version unavailable: {exc}", flush=True)
        return []


def current_graph_ontology_catalog(graph, versions, database):
    current = getattr(g, 'knowledge_graph', None) if has_request_context() else None
    is_default = current.get('isDefault', False) if current else database == default_graph_database()
    return graph_ontology_catalog(graph, versions, is_default=is_default)


def build_graph_payload() -> dict[str, Any]:
    from backend.kg_pipeline_service import version_record_summary

    # Viewing a graph must not rewrite thousands of legacy attributes first.
    graph = fetch_graph_from_neo4j(materialize_attributes=False)
    database = request_graph_database()
    versions = read_graph_version_records(database)
    catalog, tree_mode = current_graph_ontology_catalog(graph, versions, database)
    for node in graph['nodes']:
        assigned = graph_node_ontology_type(node, catalog)
        if assigned:
            node['graphOntologyId'], node['graphNodeTypeId'] = assigned
    return {
        'nodes': graph['nodes'],
        'edges': graph['edges'],
        'hierarchyTree': build_hierarchy_tree(graph['nodes']),
        'ontologyTree': build_ontology_tree(graph['nodes'], graph['edges']),
        'ontologyTreeMode': tree_mode,
        'ontologies': catalog,
        'defaultNodeId': graph['nodes'][0]['id'] if graph['nodes'] else '',
        'stats': {'nodeCount': len(graph['nodes']), 'edgeCount': len(graph['edges'])},
        'version': version_record_summary(versions[-1], details=False) if versions else None,
    }


def build_node_view(record: dict[str, Any]) -> dict[str, Any]:
    label = record['label']
    props = record['props'] or {}
    meta = LABEL_META.get(label, {'level': label, 'node_type': 'condition', 'priority': 'P3', 'status': label})
    name = props.get('name') or props.get('owner') or label
    hierarchy_path = [part for part in (meta['level'], props.get('owner'), name) if part]
    description = props.get('raw_text') or props.get('key') or f'{meta["level"]}节点：{name}'
    tags = [meta['level'], *([props['owner']] if props.get('owner') else [])]
    x, y = layout_position(label, name)
    node = {
        'id': record['id'], 'name': name, 'shortName': shorten(name), 'x': x, 'y': y,
        'type': meta['node_type'], 'level': meta['level'], 'status': meta['status'],
        'description': description, 'tags': tags, 'hierarchyPath': hierarchy_path, 'priority': meta['priority'],
        'label': label, 'owner': props.get('owner', ''), 'rawText': props.get('raw_text', ''), 'key': props.get('key', ''),
        'alias': props.get('alias', props.get('aliases', '')),
    }
    if props.get('ontology_id'):
        node.update(
            ontologyId=props['ontology_id'],
            ontologyVersion=props.get('ontology_version'),
            ontologyTypeId=props.get('ontology_type_id'),
        )
    node['semanticRole'] = semantic_role_for_node(node)
    return node


def build_edge_view(
    record: dict[str, Any], nodes_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw_relation = record['relation']
    relation = normalize_relation_type(raw_relation)
    edge = {
        'from': record['source'], 'to': record['target'],
        'label': raw_relation if record.get('ontologyRelationId') else RELATION_LABELS.get(relation, relation),
        'strength': 'critical' if relation in {'LEADS_TO', 'HAS_FAILURE_MODE'} else 'normal',
        'relationType': relation,
        'rawRelationType': raw_relation,
    }
    edge['relationGroup'] = relation_group_for_edge(edge, nodes_by_id)
    if raw_relation == '具有' and edge['relationGroup'] == 'fault_link':
        edge.update(label=raw_relation, relationType='HAS_FAILURE_MODE', strength='critical')
    return edge


def fault_search_index_labels() -> list[str]:
    configured = {
        str(alias).strip()
        for aliases in fault_query_config()['semanticRoles'].values()
        for alias in aliases
        if str(alias).strip()
    }
    return sorted(configured | set(LABEL_META))


def ensure_fault_search_index() -> None:
    database = get_database() or 'neo4j'
    if database in FAULT_SEARCH_INDEX_READY:
        return
    with FAULT_SEARCH_INDEX_LOCK:
        if database in FAULT_SEARCH_INDEX_READY:
            return
        labels = '|'.join(quote_cypher_identifier(label) for label in fault_search_index_labels())
        create_query = (
            f'CREATE FULLTEXT INDEX {quote_cypher_identifier(FAULT_SEARCH_INDEX_NAME)} IF NOT EXISTS '
            f'FOR (node:{labels}) ON EACH [node.searchText]'
        )
        with get_driver().session(database=get_database()) as session:
            session.run(
                '''
                MATCH (node)
                WHERE node.searchText IS NULL OR trim(toString(node.searchText)) = ''
                SET node.searchText = trim(
                    coalesce(toString(node.name), '') + ' ' +
                    coalesce(toString(node.alias), '') + ' ' +
                    coalesce(toString(node.aliases), '') + ' ' +
                    coalesce(toString(node.description), '') + ' ' +
                    coalesce(toString(node.rawText), '') + ' ' +
                    coalesce(toString(node.raw_text), '') + ' ' +
                    coalesce(toString(node.owner), '') + ' ' +
                    coalesce(toString(node.key), '') + ' ' +
                    reduce(text = '', label IN labels(node) | text + ' ' + label)
                )
                '''
            ).consume()
            session.run(create_query).consume()
            try:
                session.run('CALL db.awaitIndexes($timeout)', timeout=30).consume()
            except Exception:
                session.run('CALL db.awaitIndexes()').consume()
        FAULT_SEARCH_INDEX_READY.add(database)


def lightweight_query_terms(query_text: str) -> list[str]:
    variants = query_variants(query_text)
    normalized = normalize(query_text)
    subjects = query_subject_phrases(query_text)
    prioritized = unique_non_empty_texts(
        [*subjects, query_text, normalized, *variants],
        limit=10,
    )
    for group in SYNONYM_GROUPS:
        if any(term in normalized for term in group):
            prioritized.extend(term for term in group if term not in prioritized)
    for subject in OPEN_SUBJECT_TERMS:
        if subject in query_text and subject not in prioritized:
            prioritized.append(subject)
    expanded = sorted(
        (
            term for term in expanded_query_terms(variants)
            if len(compact_exact_text(term)) >= 2 and term not in prioritized
        ),
        key=lambda item: (-len(item), item),
    )
    return unique_non_empty_texts([*prioritized, *expanded], limit=24)


def lucene_query_for_terms(terms: list[str]) -> str:
    escaped: list[str] = []
    for index, term in enumerate(terms):
        value = re.sub(r'([+\-!(){}\[\]^"~*?:\\/]|&&|\|\|)', r'\\\1', term.strip())
        if value:
            boost = 5 if any(intent in term for intent in FAILURE_INTENT_TERMS) else 4 if index < 4 else 2
            escaped.append(f'"{value}"^{boost}')
    return ' OR '.join(dict.fromkeys(escaped))


def failure_intent_alignment_score(query_text: str, node: dict[str, Any]) -> float:
    query_value = normalize(query_text)
    corpus = node_corpus(node)
    if not has_failure_intent(query_variants(query_text)):
        return 0.0
    open_failure_terms = {
        '打不开', '无法打开', '不能打开', '开不了', '开启失败', '开启失效',
        '一次打不开', '不易打开', '打开困难',
    }
    positive_open_terms = {'通电后打开', '正常打开', '可以打开', '可打开', '打开成功'}
    if any(term in query_value for term in open_failure_terms):
        if any(term in corpus for term in open_failure_terms):
            return 1.0
        if any(term in corpus for term in positive_open_terms):
            return -1.0
    return 0.0


def query_subject_phrases(query_text: str) -> list[str]:
    removable_terms = sorted({
        *FAILURE_INTENT_TERMS,
        *OPEN_FAILURE_EXPANSIONS,
        *OPEN_DELAY_EXPRESSIONS,
        '发生', '出现', '存在', '问题', '故障', '现象',
    }, key=len, reverse=True)
    subjects: list[str] = []
    for source in (str(query_text or '').lower().strip(), normalize(query_text)):
        subject = source
        for term in removable_terms:
            subject = subject.replace(term, ' ')
        subjects.extend(
            compact_exact_text(part)
            for part in re.split(r'[\s，,。；;、]+', subject)
            if len(compact_exact_text(part)) >= 2
        )
    return unique_non_empty_texts(subjects, limit=8)


def query_subject_match_score(query_text: str, node: dict[str, Any]) -> float:
    subjects = query_subject_phrases(query_text)
    if not subjects:
        return 0.0
    node_values = [
        compact_exact_text(str(node.get(field) or ''))
        for field in ('name', 'alias', 'owner', 'rawText', 'description')
        if compact_exact_text(str(node.get(field) or ''))
    ]
    best = 0.0
    for subject in subjects:
        for value in node_values:
            if subject == value:
                best = max(best, 1.0)
            elif subject in value or value in subject:
                shorter = subject if len(subject) <= len(value) else value
                longer = value if len(value) >= len(subject) else subject
                if len(shorter) >= 4:
                    containment_score = 0.99 if longer.endswith(shorter) else 0.97
                else:
                    overlap = len(shorter) / max(1, len(longer))
                    containment_score = 0.88 + overlap * 0.1
                best = max(best, containment_score)
            else:
                best = max(best, SequenceMatcher(None, subject, value).ratio() * 0.7)
    return min(1.0, best)


def entity_entry_priority(query_text: str, node: dict[str, Any]) -> float:
    if semantic_role_for_node(node) != 'entity':
        return 0.0
    subject_match = query_subject_match_score(query_text, node)
    return subject_match if subject_match >= 0.75 else 0.0


def recall_fault_candidates(
    session: Any, query_text: str, terms: list[str], *,
    index_name: str = FAULT_SEARCH_INDEX_NAME,
    allowed_labels: set[str] | None = None,
) -> list[dict[str, Any]]:
    limit = int(fault_query_config()['limits']['candidateTopK'])
    lucene_query = lucene_query_for_terms(terms)
    if not lucene_query:
        return []
    recall_query = '''
        CALL db.index.fulltext.queryNodes($indexName, $searchQuery, {limit: $limit})
        YIELD node, score
        RETURN elementId(node) AS id, labels(node)[0] AS label, labels(node) AS labels,
               properties(node) AS props, score
        ORDER BY score DESC
        LIMIT $limit
    '''
    records_by_id: dict[str, dict[str, Any]] = {}
    query_specs = [(lucene_query, limit)]
    for subject in query_subject_phrases(query_text):
        subject_query = lucene_query_for_terms([subject])
        if subject_query:
            query_specs.append((subject_query, min(20, limit)))
    for term in terms[:8]:
        exact_query = lucene_query_for_terms([term])
        if exact_query:
            query_specs.append((exact_query, min(12, limit)))
    for search_query, query_limit in query_specs:
        for record in session.run(
            recall_query,
            indexName=index_name,
            searchQuery=search_query,
            limit=query_limit,
        ).data():
            node_id = str(record.get('id') or '')
            if not node_id:
                continue
            previous = records_by_id.get(node_id)
            if not previous or float(record.get('score') or 0.0) > float(previous.get('score') or 0.0):
                records_by_id[node_id] = record
    records = sorted(
        records_by_id.values(),
        key=lambda record: -float(record.get('score') or 0.0),
    )[:limit]
    candidates: list[dict[str, Any]] = []
    max_index_score = max((float(record.get('score') or 0.0) for record in records), default=1.0)
    variants = query_variants(query_text)
    for record in records:
        if allowed_labels is not None:
            matching_labels = allowed_labels.intersection(record.get('labels') or [record.get('label')])
            if not matching_labels:
                continue
            record = {**record, 'label': sorted(matching_labels)[0]}
        if is_ontology_placeholder_record(record):
            continue
        node = build_node_view(record)
        index_score = float(record.get('score') or 0.0) / max(1.0, max_index_score)
        keyword_score = keyword_query_node_score(variants, node)
        fuzzy_score = fuzzy_query_node_score(variants, node)
        exact_match = query_exactly_matches_node(variants, node)
        intent_alignment = failure_intent_alignment_score(query_text, node)
        subject_match = query_subject_match_score(query_text, node)
        entity_priority = entity_entry_priority(query_text, node)
        recall_score = max(
            0.0,
            min(
                1.0,
                index_score * 0.3
                + keyword_score * 0.15
                + fuzzy_score * 0.05
                + subject_match * 0.35
                + max(0.0, intent_alignment) * 0.25
                + min(0.0, intent_alignment) * 0.35,
            ),
        )
        candidates.append({
            **node,
            'indexScore': round(index_score, 6),
            'keywordMatchScore': round(keyword_score, 6),
            'fuzzyMatchScore': round(fuzzy_score, 6),
            'failureIntentAlignment': round(intent_alignment, 6),
            'subjectMatchScore': round(subject_match, 6),
            'entityEntryPriority': round(entity_priority, 6),
            'exactTextMatch': exact_match,
            'hybridRecallScore': round(recall_score, 6),
            'score': confidence_ratio_to_percent(1.0 if exact_match else min(recall_score, 0.99)),
        })
    candidates.sort(key=lambda item: (
        -float(item.get('entityEntryPriority', 0.0)),
        -float(item['hybridRecallScore']),
        -float(item.get('subjectMatchScore', 0.0)),
        item.get('name', ''),
    ))
    return candidates


def prioritize_explicit_entity_candidates(
    query_text: str,
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    explicit_entities = [
        candidate for candidate in candidates
        if semantic_role_for_node(candidate) == 'entity'
        and float(candidate.get('subjectMatchScore', 0.0)) >= 0.75
    ]
    if not explicit_entities:
        return candidates

    explicit_entity_ids = {candidate['id'] for candidate in explicit_entities}
    explicit_entities.sort(key=lambda item: (
        -float(item.get('subjectMatchScore', 0.0)),
        -float(item.get('hybridRecallScore', 0.0)),
        len(str(item.get('name') or '')),
        item.get('name', ''),
    ))
    remaining = [
        candidate for candidate in candidates
        if candidate.get('id') not in explicit_entity_ids
    ]
    return [*explicit_entities, *remaining]


def configured_fault_relation_types() -> list[str]:
    allowed_groups = set(fault_query_config()['allowedRelationGroups'])
    values: set[str] = set()
    for group, aliases in fault_query_config()['relationGroups'].items():
        if group in allowed_groups:
            values.update(str(alias).strip() for alias in aliases if str(alias).strip())
    return sorted(values)


def available_fault_relation_types(session: Any) -> list[str]:
    configured = set(configured_fault_relation_types())
    try:
        records = session.run(
            'CALL db.relationshipTypes() YIELD relationshipType RETURN relationshipType'
        ).data()
        existing = {
            str(record.get('relationshipType') or '').strip()
            for record in records
            if str(record.get('relationshipType') or '').strip()
        }
        return sorted(configured & existing)
    except Exception as exc:
        print(f'[FaultChainQuery] relationship type discovery failed: {exc}', flush=True)
        return sorted(configured)


def fetch_local_fault_subgraph(
    session: Any,
    entries: list[dict[str, Any]],
) -> tuple[dict[str, Any], int]:
    limits = fault_query_config()['limits']
    max_depth = max(1, min(5, int(limits['maxDepth'])))
    max_nodes = int(limits['maxResultNodes'])
    max_edges = int(limits['maxResultEdges'])
    path_limit = max(max_edges * 3, len(entries) * 20)
    relation_types = available_fault_relation_types(session)
    if not relation_types:
        return {
            'nodes': [{key: value for key, value in entry.items() if key != 'faultChainSubgraph'} for entry in entries],
            'edges': [],
        }, 0
    relation_pattern = '|'.join(
        quote_cypher_identifier(relation)
        for relation in relation_types
    )
    query = f'''
        UNWIND $entryIds AS entryId
        MATCH (start) WHERE elementId(start) = entryId
        MATCH path = (start)-[rels:{relation_pattern}*1..{max_depth}]-(neighbor)
        RETURN [node IN nodes(path) | {{
                   id: elementId(node), label: labels(node)[0], props: properties(node)
               }}] AS nodes,
               [rel IN relationships(path) | {{
                   source: elementId(startNode(rel)),
                   relation: type(rel),
                   target: elementId(endNode(rel))
               }}] AS edges
        ORDER BY length(path)
        LIMIT $pathLimit
    '''
    started = time.perf_counter()
    records = session.run(
        query,
        entryIds=[entry['id'] for entry in entries],
        pathLimit=path_limit,
    ).data()
    query_cost = (time.perf_counter() - started) * 1000
    record_fault_chain_step(
        'neo4j_expand',
        started,
        entries=len(entries),
        paths=len(records),
        maxDepth=max_depth,
        relationTypes=len(relation_types),
    )
    explain_slow_neo4j_query(
        session,
        'fault_chain_expand',
        query.replace('$entryIds', '[]').replace('$pathLimit', str(path_limit)),
        query_cost,
    )

    build_started = time.perf_counter()
    nodes_by_id = {
        entry['id']: {
            key: value
            for key, value in entry.items()
            if key != 'faultChainSubgraph'
        }
        for entry in entries
    }
    edges_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    degree: dict[str, int] = defaultdict(int)
    max_edges_per_node = int(limits['maxEdgesPerNode'])
    for record in records:
        for raw_node in record.get('nodes') or []:
            node_id = str(raw_node.get('id') or '')
            if node_id and node_id not in nodes_by_id and len(nodes_by_id) < max_nodes:
                nodes_by_id[node_id] = build_node_view(raw_node)
        for raw_edge in record.get('edges') or []:
            source = str(raw_edge.get('source') or '')
            target = str(raw_edge.get('target') or '')
            relation = str(raw_edge.get('relation') or '')
            key = (source, relation, target)
            if (
                not source or not target or key in edges_by_key
                or source not in nodes_by_id or target not in nodes_by_id
                or degree[source] >= max_edges_per_node or degree[target] >= max_edges_per_node
                or len(edges_by_key) >= max_edges
            ):
                continue
            edges_by_key[key] = build_edge_view(raw_edge, nodes_by_id)
            degree[source] += 1
            degree[target] += 1
    graph = {'nodes': list(nodes_by_id.values()), 'edges': list(edges_by_key.values())}
    record_fault_chain_step(
        'build_subgraph',
        build_started,
        records=len(records),
        nodes=len(graph['nodes']),
        edges=len(graph['edges']),
    )
    return graph, len(records)


def subgraph_metadata(graph: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    roles = {fault_chain_node_category(node) for node in graph['nodes']}
    expected_roles = set(fault_query_config()['expectedSemanticRoles'])
    relation_weights = fault_query_config()['relationGroupWeights']
    relation_scores = [
        float(relation_weights.get(relation_group_for_edge(edge), 0.0))
        for edge in graph['edges']
    ]
    serializable_nodes = [
        {
            key: value
            for key, value in node.items()
            if key != 'faultChainSubgraph'
        }
        for node in graph['nodes']
    ]
    serializable_edges = [dict(edge) for edge in graph['edges']]
    metadata = {
        'nodes': serializable_nodes,
        'edges': serializable_edges,
        'nodeIds': [node['id'] for node in serializable_nodes],
        'categories': sorted(roles),
        'completeness': round(len(roles & expected_roles) / max(1, len(expected_roles)), 6),
        'averageDepth': 1.0,
        'relationGroupScore': round(sum(relation_scores) / max(1, len(relation_scores)), 6),
    }
    for key in ('primaryFaultNodeId', 'primaryChainNodeIds', 'focusCauseNodeIds', 'directFaultNodeIds'):
        if key in graph:
            metadata[key] = graph[key]
    return metadata


def focus_fault_chain_graph(
    graph: dict[str, list[dict[str, Any]]],
    start_id: str,
) -> dict[str, list[dict[str, Any]]]:
    node_map = {str(node.get('id') or ''): node for node in graph['nodes']}
    if start_id not in node_map:
        return {'nodes': [], 'edges': []}

    causal_edges = [
        edge for edge in graph['edges']
        if relation_group_for_edge(edge) == 'causal_link'
    ]
    causal_adjacency: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for edge in causal_edges:
        source = str(edge.get('from') or '')
        target = str(edge.get('to') or '')
        if source in node_map and target in node_map:
            causal_adjacency[source].append((target, edge))
            causal_adjacency[target].append((source, edge))

    anchors = [start_id] if start_id in causal_adjacency else []
    connecting_edges: list[dict[str, Any]] = []
    if not anchors:
        for edge in graph['edges']:
            source = str(edge.get('from') or '')
            target = str(edge.get('to') or '')
            neighbor_id = target if source == start_id else source if target == start_id else ''
            if neighbor_id and neighbor_id in causal_adjacency:
                anchors.append(neighbor_id)
                connecting_edges.append(edge)

    max_depth = int(fault_query_config()['limits']['maxDepth'])
    backbone_ids = {start_id, *anchors}
    queue: deque[tuple[str, int]] = deque((anchor, 0) for anchor in anchors)
    selected_edges: dict[tuple[str, str, str], dict[str, Any]] = {}
    for edge in connecting_edges:
        selected_edges[(
            str(edge.get('from') or ''),
            str(edge.get('relationType') or edge.get('label') or ''),
            str(edge.get('to') or ''),
        )] = edge

    visited = set(anchors)
    while queue:
        node_id, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for neighbor_id, edge in causal_adjacency.get(node_id, []):
            backbone_ids.add(neighbor_id)
            selected_edges[(
                str(edge.get('from') or ''),
                str(edge.get('relationType') or edge.get('label') or ''),
                str(edge.get('to') or ''),
            )] = edge
            if neighbor_id not in visited:
                visited.add(neighbor_id)
                queue.append((neighbor_id, depth + 1))

    relation_weights = fault_query_config()['relationGroupWeights']
    support_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in graph['edges']:
        if relation_group_for_edge(edge) == 'causal_link':
            continue
        source = str(edge.get('from') or '')
        target = str(edge.get('to') or '')
        if source in backbone_ids and target not in backbone_ids:
            support_edges[source].append(edge)
        elif target in backbone_ids and source not in backbone_ids:
            support_edges[target].append(edge)

    selected_node_ids = set(backbone_ids)
    for backbone_id, edges in support_edges.items():
        edges.sort(key=lambda edge: (
            -float(relation_weights.get(relation_group_for_edge(edge), 0.0)),
            str(edge.get('label') or ''),
        ))
        for edge in edges:
            source = str(edge.get('from') or '')
            target = str(edge.get('to') or '')
            selected_node_ids.update((source, target))
            selected_edges[(
                source,
                str(edge.get('relationType') or edge.get('label') or ''),
                target,
            )] = edge

    return {
        'nodes': [node_map[node_id] for node_id in selected_node_ids if node_id in node_map],
        'edges': [
            edge for edge in selected_edges.values()
            if str(edge.get('from') or '') in selected_node_ids
            and str(edge.get('to') or '') in selected_node_ids
        ],
    }


def merge_all_direct_relations(
    session: Any,
    graph: dict[str, list[dict[str, Any]]],
    node_id: str,
) -> dict[str, list[dict[str, Any]]]:
    records = session.run(
        '''
        MATCH (start)-[rel]-(neighbor)
        WHERE elementId(start) = $nodeId
        RETURN elementId(neighbor) AS id,
               labels(neighbor)[0] AS label,
               properties(neighbor) AS props,
               elementId(startNode(rel)) AS source,
               type(rel) AS relation,
               elementId(endNode(rel)) AS target
        ''',
        nodeId=node_id,
    ).data()
    nodes_by_id = {str(node.get('id') or ''): node for node in graph['nodes']}
    edges_by_key = {
        (
            str(edge.get('from') or ''),
            str(edge.get('relationType') or edge.get('label') or ''),
            str(edge.get('to') or ''),
        ): edge
        for edge in graph['edges']
    }
    for record in records:
        neighbor_id = str(record.get('id') or '')
        if neighbor_id and neighbor_id not in nodes_by_id:
            nodes_by_id[neighbor_id] = build_node_view(record)
        edge = build_edge_view(record, nodes_by_id)
        edges_by_key[(
            str(edge.get('from') or ''),
            str(edge.get('relationType') or edge.get('label') or ''),
            str(edge.get('to') or ''),
        )] = edge
    return {'nodes': list(nodes_by_id.values()), 'edges': list(edges_by_key.values())}


def fault_mode_anchor_ids(
    graph: dict[str, list[dict[str, Any]]],
    start_id: str,
) -> list[str]:
    node_map = {str(node.get('id') or ''): node for node in graph['nodes']}
    start_node = node_map.get(start_id)
    if not start_node:
        return []

    anchors: set[str] = set()
    allowed_groups = set(fault_query_config()['allowedRelationGroups'])
    if semantic_role_for_node(start_node) == 'fault_mode':
        return [start_id]
    for edge in graph['edges']:
        if relation_group_for_edge(edge) not in allowed_groups:
            continue
        source = str(edge.get('from') or '')
        target = str(edge.get('to') or '')
        neighbor_id = target if source == start_id else source if target == start_id else ''
        neighbor = node_map.get(neighbor_id)
        if neighbor and semantic_role_for_node(neighbor) == 'fault_mode':
            anchors.add(neighbor_id)
    return sorted(anchors)


def fault_mode_level_rank(node: dict[str, Any]) -> int:
    level = str(node.get('level') or node.get('label') or '')
    if '组件' in level or '零部组件' in level:
        return 0
    if '单机' in level:
        return 1
    if '系统' in level:
        return 2
    if '总体' in level:
        return 3
    return 99


def primary_fault_anchor_id(
    graph: dict[str, list[dict[str, Any]]],
    start_id: str,
    query_text: str = '',
) -> str:
    anchor_ids = fault_mode_anchor_ids(graph, start_id)
    if not anchor_ids:
        return ''
    if len(anchor_ids) == 1:
        return anchor_ids[0]

    node_map = {str(node.get('id') or ''): node for node in graph['nodes']}
    start_node = node_map.get(start_id, {})
    context_rank = fault_mode_level_rank(start_node)
    if context_rank < 99:
        same_stage = [
            anchor_id
            for anchor_id in anchor_ids
            if fault_mode_level_rank(node_map.get(anchor_id, {})) == context_rank
        ]
        if same_stage:
            anchor_ids = same_stage

    context_texts = [
        query_text,
        str(start_node.get('name') or ''),
        str(start_node.get('owner') or ''),
        str(start_node.get('rawText') or ''),
    ]
    return min(
        anchor_ids,
        key=lambda anchor_id: (
            -keyword_query_node_score(context_texts, node_map.get(anchor_id, {})),
            -query_subject_match_score(query_text, node_map.get(anchor_id, {})),
            fault_mode_level_rank(node_map.get(anchor_id, {})),
            str(node_map.get(anchor_id, {}).get('name') or ''),
            anchor_id,
        ),
    )


def merge_causal_chains_for_focus(
    session: Any,
    graph: dict[str, list[dict[str, Any]]],
    start_id: str,
    query_text: str = '',
) -> dict[str, list[dict[str, Any]]]:
    anchor_id = primary_fault_anchor_id(graph, start_id, query_text)
    if not anchor_id:
        return graph

    if anchor_id != start_id:
        graph = merge_all_direct_relations(session, graph, anchor_id)
    causal_relation_types = [
        str(relation).strip()
        for relation in fault_query_config()['relationGroups'].get('causal_link', [])
        if str(relation).strip()
    ]
    if not causal_relation_types:
        return graph

    max_depth = max(1, min(5, int(fault_query_config()['limits']['maxDepth'])))
    relation_pattern = '|'.join(
        quote_cypher_identifier(relation)
        for relation in causal_relation_types
    )
    path_limit = min(
        int(fault_query_config()['limits']['maxResultEdges']),
        max(24, max_depth * 16),
    )
    records = session.run(
        f'''
        MATCH (anchor) WHERE elementId(anchor) = $anchorId
        MATCH path = (anchor)-[rels:{relation_pattern}*1..{max_depth}]->(neighbor)
        RETURN [node IN nodes(path) | {{
                   id: elementId(node), label: labels(node)[0], props: properties(node)
               }}] AS nodes,
               [rel IN relationships(path) | {{
                   source: elementId(startNode(rel)),
                   relation: type(rel),
                   target: elementId(endNode(rel))
               }}] AS edges
        ORDER BY length(path)
        LIMIT $pathLimit
        ''',
        anchorId=anchor_id,
        pathLimit=path_limit,
    ).data()

    nodes_by_id = {str(node.get('id') or ''): node for node in graph['nodes']}
    edges_by_key = {
        (
            str(edge.get('from') or ''),
            str(edge.get('relationType') or edge.get('label') or ''),
            str(edge.get('to') or ''),
        ): edge
        for edge in graph['edges']
    }
    for record in records:
        for raw_node in record.get('nodes') or []:
            node_id = str(raw_node.get('id') or '')
            if node_id and node_id not in nodes_by_id:
                nodes_by_id[node_id] = build_node_view(raw_node)
        for raw_edge in record.get('edges') or []:
            edge = build_edge_view(raw_edge)
            edges_by_key[(
                str(edge.get('from') or ''),
                str(edge.get('relationType') or edge.get('label') or ''),
                str(edge.get('to') or ''),
            )] = edge
    return {'nodes': list(nodes_by_id.values()), 'edges': list(edges_by_key.values())}


def select_primary_causal_chain(
    graph: dict[str, list[dict[str, Any]]],
    anchor_id: str,
    query_text: str,
    focus_node: dict[str, Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    node_map = {str(node.get('id') or ''): node for node in graph['nodes']}
    if anchor_id not in node_map:
        return [], []

    outgoing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in graph['edges']:
        source = str(edge.get('from') or '')
        target = str(edge.get('to') or '')
        if (
            relation_group_for_edge(edge) == 'causal_link'
            and semantic_role_for_node(node_map.get(source, {})) == 'fault_mode'
            and semantic_role_for_node(node_map.get(target, {})) == 'fault_mode'
        ):
            outgoing[source].append(edge)

    max_depth = max(1, min(5, int(fault_query_config()['limits']['maxDepth'])))
    branch_limit = max(2, min(8, int(fault_query_config()['limits']['maxEdgesPerNode'])))
    paths: list[tuple[list[str], list[dict[str, Any]]]] = []

    def walk(node_id: str, node_ids: list[str], edges: list[dict[str, Any]]) -> None:
        if len(edges) >= max_depth or len(paths) >= 256:
            paths.append((node_ids, edges))
            return
        candidates = [
            edge
            for edge in outgoing.get(node_id, [])
            if str(edge.get('to') or '') not in node_ids
        ]
        candidates.sort(key=lambda edge: (
            fault_mode_level_rank(node_map.get(str(edge.get('to') or ''), {})),
            str(node_map.get(str(edge.get('to') or ''), {}).get('name') or ''),
            str(edge.get('to') or ''),
        ))
        if not candidates:
            paths.append((node_ids, edges))
            return
        for edge in candidates[:branch_limit]:
            target_id = str(edge.get('to') or '')
            walk(target_id, [*node_ids, target_id], [*edges, edge])

    walk(anchor_id, [anchor_id], [])
    if not paths:
        return [anchor_id], []

    context_texts = [
        query_text,
        str(focus_node.get('name') or ''),
        str(focus_node.get('owner') or ''),
        str(node_map[anchor_id].get('name') or ''),
    ]

    def path_sort_key(path: tuple[list[str], list[dict[str, Any]]]) -> tuple[Any, ...]:
        node_ids, path_edges = path
        ranks = [fault_mode_level_rank(node_map.get(node_id, {})) for node_id in node_ids]
        known_ranks = [rank for rank in ranks if rank < 99]
        max_rank = max(known_ranks, default=-1)
        terminal_rank = ranks[-1] if ranks and ranks[-1] < 99 else -1
        progressions = sum(
            1
            for left, right in zip(ranks, ranks[1:])
            if left < 99 and right < 99 and right > left
        )
        regressions = sum(
            1
            for left, right in zip(ranks, ranks[1:])
            if left < 99 and right < 99 and right < left
        )
        relevance = sum(
            keyword_query_node_score(context_texts, node_map.get(node_id, {}))
            + query_subject_match_score(query_text, node_map.get(node_id, {})) * 0.35
            for node_id in node_ids[1:]
        )
        names = tuple(str(node_map.get(node_id, {}).get('name') or '') for node_id in node_ids)
        return (
            -max_rank,
            -terminal_rank,
            regressions,
            -progressions,
            -round(relevance, 6),
            -len(path_edges),
            names,
        )

    return min(paths, key=path_sort_key)


def build_query_display_graph(
    graph: dict[str, list[dict[str, Any]]],
    start_id: str,
    query_text: str = '',
) -> dict[str, Any]:
    node_map = {str(node.get('id') or ''): node for node in graph['nodes']}
    start_node = node_map.get(start_id)
    if not start_node:
        return {'nodes': [], 'edges': []}

    selected_node_ids = {start_id}
    selected_edges: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add_edge(edge: dict[str, Any]) -> None:
        source = str(edge.get('from') or '')
        target = str(edge.get('to') or '')
        selected_node_ids.update((source, target))
        selected_edges[(
            source,
            str(edge.get('relationType') or edge.get('label') or ''),
            target,
        )] = edge

    start_role = semantic_role_for_node(start_node)
    if start_role == 'entity':
        direct_fault_node_ids: set[str] = set()
        for edge in graph['edges']:
            source = str(edge.get('from') or '')
            target = str(edge.get('to') or '')
            neighbor_id = target if source == start_id else source if target == start_id else ''
            neighbor = node_map.get(neighbor_id)
            if (
                neighbor
                and semantic_role_for_node(neighbor) == 'fault_mode'
                and relation_group_for_edge(edge) == 'fault_link'
            ):
                direct_fault_node_ids.add(neighbor_id)
                add_edge(edge)
        return {
            'nodes': sorted(
                (node_map[node_id] for node_id in selected_node_ids if node_id in node_map),
                key=lambda item: (
                    0 if str(item.get('id') or '') == start_id else 1,
                    fault_mode_level_rank(item),
                    str(item.get('name') or ''),
                ),
            ),
            'edges': list(selected_edges.values()),
            'primaryFaultNodeId': '',
            'primaryChainNodeIds': [],
            'focusCauseNodeIds': [],
            'directFaultNodeIds': sorted(
                direct_fault_node_ids,
                key=lambda node_id: (
                    fault_mode_level_rank(node_map.get(node_id, {})),
                    str(node_map.get(node_id, {}).get('name') or ''),
                    node_id,
                ),
            ),
        }

    # Only a selected fault-mode node is allowed to expand a complete causal
    # chain. Other semantic node types keep a one-hop context.
    if start_role != 'fault_mode':
        for edge in graph['edges']:
            if start_id in {str(edge.get('from') or ''), str(edge.get('to') or '')}:
                add_edge(edge)
        return {
            'nodes': [node_map[node_id] for node_id in selected_node_ids if node_id in node_map],
            'edges': list(selected_edges.values()),
            'primaryFaultNodeId': '',
            'primaryChainNodeIds': [],
            'focusCauseNodeIds': [],
        }

    # Keep every direct business relation of the matched node. Causal relations
    # are added separately below so only their primary branch is expanded.
    for edge in graph['edges']:
        source = str(edge.get('from') or '')
        target = str(edge.get('to') or '')
        relation_group = relation_group_for_edge(edge)
        if (
            start_id in {source, target}
            and relation_group != 'causal_link'
        ):
            add_edge(edge)

    anchor_id = primary_fault_anchor_id(graph, start_id, query_text)
    chain_node_ids: list[str] = []
    if anchor_id:
        chain_node_ids, chain_edges = select_primary_causal_chain(
            graph,
            anchor_id,
            query_text,
            start_node,
        )
        selected_node_ids.update(chain_node_ids)
        for edge in chain_edges:
            add_edge(edge)

        if start_id != anchor_id:
            for edge in graph['edges']:
                source = str(edge.get('from') or '')
                target = str(edge.get('to') or '')
                if (
                    {source, target} == {start_id, anchor_id}
                    and relation_group_for_edge(edge) == 'causal_link'
                ):
                    add_edge(edge)

    cause_node_ids: set[str] = set()
    chain_node_id_set = set(chain_node_ids)
    if anchor_id:
        for edge in graph['edges']:
            source = str(edge.get('from') or '')
            target = str(edge.get('to') or '')
            if (
                relation_group_for_edge(edge) == 'causal_link'
                and target == anchor_id
                and source in node_map
                and source not in chain_node_id_set
            ):
                cause_node_ids.add(source)
                add_edge(edge)

    nodes = sorted(
        (node_map[node_id] for node_id in selected_node_ids if node_id in node_map),
        key=lambda item: (
            0 if str(item.get('id') or '') == start_id else 1,
            0 if semantic_role_for_node(item) == 'fault_mode' else 1,
            fault_mode_level_rank(item),
            str(item.get('name') or ''),
        ),
    )
    edges = sorted(
        (
            edge
            for edge in selected_edges.values()
            if str(edge.get('from') or '') in selected_node_ids
            and str(edge.get('to') or '') in selected_node_ids
        ),
        key=lambda edge: (
            0 if relation_group_for_edge(edge) == 'causal_link' else 1,
            str(edge.get('from') or ''),
            str(edge.get('to') or ''),
            str(edge.get('label') or ''),
        ),
    )
    return {
        'nodes': nodes,
        'edges': edges,
        'primaryFaultNodeId': anchor_id,
        'primaryChainNodeIds': chain_node_ids,
        'focusCauseNodeIds': sorted(
            cause_node_ids,
            key=lambda node_id: (
                fault_mode_level_rank(node_map.get(node_id, {})),
                str(node_map.get(node_id, {}).get('name') or ''),
                node_id,
            ),
        ),
    }


def related_query_coverage_score(
    query_text: str,
    start_id: str,
    graph: dict[str, list[dict[str, Any]]],
) -> float:
    node_map = {str(node.get('id') or ''): node for node in graph['nodes']}
    start_node = node_map.get(start_id)
    if not start_node:
        return 0.0
    query_value = compact_exact_text(normalize(query_text))
    if not query_value:
        return 0.0

    related_nodes = [start_node]
    for edge in graph['edges']:
        source = str(edge.get('from') or '')
        target = str(edge.get('to') or '')
        neighbor_id = target if source == start_id else source if target == start_id else ''
        neighbor = node_map.get(neighbor_id)
        if neighbor and all(item['id'] != neighbor['id'] for item in related_nodes):
            related_nodes.append(neighbor)

    corpus = compact_exact_text(normalize(' '.join(
        str(node.get(field) or '')
        for node in related_nodes
        for field in ('name', 'alias', 'owner', 'rawText', 'description')
    )))
    query_grams = text_bigrams(query_value)
    if not query_grams:
        return 0.0
    coverage = len(query_grams & text_bigrams(corpus)) / len(query_grams)
    split_bonus = 0.0
    if len(related_nodes) > 1:
        individual_coverages = []
        for node in related_nodes:
            node_text = compact_exact_text(normalize(' '.join(
                str(node.get(field) or '')
                for field in ('name', 'alias', 'owner', 'rawText', 'description')
            )))
            individual_coverages.append(len(query_grams & text_bigrams(node_text)) / len(query_grams))
        if coverage >= 0.75 and max(individual_coverages, default=0.0) < coverage:
            split_bonus = 0.2
    return min(1.0, coverage + split_bonus)


def direct_query_coverage_score(query_text: str, node: dict[str, Any]) -> float:
    query_values = unique_non_empty_texts(
        [query_text, normalize(query_text), *query_subject_phrases(query_text)],
        limit=8,
    )
    node_values = unique_non_empty_texts([
        str(node.get('name', '')),
        str(node.get('alias', '')),
        str(node.get('rawText', '')),
        str(node.get('key', '')),
    ], limit=8)
    best = 0.0
    for query_value in query_values:
        compact_query = compact_exact_text(query_value)
        if not compact_query:
            continue
        query_grams = text_bigrams(compact_query)
        for node_value in node_values:
            compact_node = compact_exact_text(normalize(node_value))
            if not compact_node:
                continue
            if compact_query == compact_node:
                best = max(best, 1.0)
            elif compact_query in compact_node or compact_node in compact_query:
                shorter = min(len(compact_query), len(compact_node))
                longer = max(len(compact_query), len(compact_node))
                if shorter >= 2:
                    best = max(best, min(1.0, 0.55 + shorter / max(1, longer) * 0.45))
            else:
                node_grams = text_bigrams(compact_node)
                if query_grams and node_grams:
                    best = max(best, len(query_grams & node_grams) / len(query_grams))
    return min(1.0, best)


def visible_query_coverage_score(query_text: str, node: dict[str, Any]) -> float:
    query_values = unique_non_empty_texts(
        [query_text, normalize(query_text), *query_subject_phrases(query_text)],
        limit=8,
    )
    node_values = unique_non_empty_texts([
        str(node.get('name', '')),
        str(node.get('alias', '')),
        str(node.get('key', '')),
    ], limit=6)
    best = 0.0
    for query_value in query_values:
        compact_query = compact_exact_text(query_value)
        if not compact_query:
            continue
        query_grams = text_bigrams(compact_query)
        for node_value in node_values:
            compact_node = compact_exact_text(normalize(node_value))
            if not compact_node:
                continue
            if compact_query == compact_node:
                best = max(best, 1.0)
            elif compact_query in compact_node or compact_node in compact_query:
                shorter = min(len(compact_query), len(compact_node))
                longer = max(len(compact_query), len(compact_node))
                if shorter >= 2:
                    best = max(best, min(1.0, 0.55 + shorter / max(1, longer) * 0.45))
            else:
                node_grams = text_bigrams(compact_node)
                if query_grams and node_grams:
                    best = max(best, len(query_grams & node_grams) / len(query_grams))
    return min(1.0, best)


def final_relevance_score(query_text: str, candidate: dict[str, Any]) -> float:
    direct_coverage = float(candidate.get('directQueryCoverage', 0.0))
    visible_coverage = float(candidate.get('visibleQueryCoverage', direct_coverage))
    keyword_score = float(candidate.get('keywordMatchScore', 0.0))
    subject_score = float(candidate.get('subjectMatchScore', 0.0))
    intent_score = max(0.0, float(candidate.get('failureIntentAlignment', 0.0)))
    related_score = float(candidate.get('relatedQueryCoverage', 0.0))
    if candidate.get('exactTextMatch'):
        return 1.0
    return min(
        1.0,
        direct_coverage * 0.42
        + visible_coverage * 0.18
        + keyword_score * 0.18
        + subject_score * 0.10
        + intent_score * 0.08
        + related_score * 0.04,
    )


def unrelated_candidate_penalty(query_text: str, candidate: dict[str, Any]) -> float:
    relevance = final_relevance_score(query_text, candidate)
    penalty = 0.0
    direct_coverage = float(candidate.get('directQueryCoverage', 0.0))
    visible_coverage = float(candidate.get('visibleQueryCoverage', direct_coverage))
    intent_score = float(candidate.get('failureIntentAlignment', 0.0))
    if (
        has_failure_intent(query_variants(query_text))
        and not candidate.get('exactTextMatch')
        and visible_coverage < 0.18
        and intent_score <= 0.0
    ):
        penalty = 0.18

    if (
        semantic_role_for_node(candidate) == 'entity'
        and not candidate.get('exactTextMatch')
        and visible_coverage < 0.12
    ):
        penalty = max(penalty, 0.22)

    if relevance < 0.28:
        penalty = max(penalty, (0.28 - relevance) * 1.25)
    return min(0.35, penalty)


def find_fault_nodes_by_name(session: Any, name: str, preferred_node_id: str = '') -> list[dict[str, Any]]:
    records = session.run(
        """
        MATCH (node)
        WITH node, coalesce(labels(node)[0], '') AS label
        WITH node, label, CASE
            WHEN toString(node.name) <> '' THEN toString(node.name)
            WHEN toString(node.owner) <> '' THEN toString(node.owner)
            ELSE label
        END AS displayName
        WHERE toLower(trim(displayName)) = toLower($name)
        RETURN elementId(node) AS id, label, properties(node) AS props
        ORDER BY CASE WHEN id = $preferredNodeId THEN 0 ELSE 1 END,
                 CASE WHEN displayName = $name THEN 0 ELSE 1 END, label, coalesce(node.owner, ''), id
        """,
        name=name,
        preferredNodeId=preferred_node_id,
    )
    matches: list[dict[str, Any]] = []
    for record in records:
        if is_ontology_placeholder_record(record):
            continue
        matches.append({**build_node_view(record), 'exactTextMatch': True, 'score': 100, 'rankSource': 'exact-name'})
        if len(matches) == FAULT_TOP_MATCH_LIMIT:
            break
    return matches


def build_fault_chain_for_focus(
    session: Any, node: dict[str, Any], query_text: str,
    *, for_fta: bool = False,
) -> dict[str, Any]:
    node_id = node['id']
    graph = merge_all_direct_relations(session, {'nodes': [node], 'edges': []}, node_id)
    if for_fta:
        # The UI may select a single branch. FTA needs all causes and effects.
        return fetch_fta_causal_graph(session, graph, node_id)
    if semantic_role_for_node(node) == 'fault_mode':
        graph = merge_causal_chains_for_focus(session, graph, node_id, query_text)
    display_graph = build_query_display_graph(graph, node_id, query_text)
    node['faultChainSubgraph'] = subgraph_metadata(display_graph)
    return display_graph


def query_fault_chain_from_neo4j(
    query_text: str,
    preferred_node_id: str = '',
    *,
    fmea_only: bool = False,
    for_fta: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    database = get_database()
    if not fmea_only:
        with get_driver().session(database=database) as session:
            name_lookup_started = time.perf_counter()
            exact_matches = find_fault_nodes_by_name(session, query_text.strip(), preferred_node_id)
            record_fault_chain_step('exact_name_lookup', name_lookup_started, candidates=len(exact_matches))
            if exact_matches:
                return exact_matches, build_fault_chain_for_focus(session, exact_matches[0], query_text, for_fta=for_fta)

    normalize_started = time.perf_counter()
    terms = lightweight_query_terms(query_text)
    record_fault_chain_step('normalize', normalize_started, variants=len(query_variants(query_text)), terms=len(terms))

    if fmea_only:
        ensure_fmea_search_index()
    else:
        ensure_fault_search_index()
    with get_driver().session(database=database) as session:
        recall_started = time.perf_counter()
        if fmea_only:
            candidates = recall_fault_candidates(
                session, query_text, terms,
                index_name=FMEA_SEARCH_INDEX_NAME,
                allowed_labels=FMEA_ENTITY_LABELS | FMEA_FAULT_LABELS,
            )
        else:
            candidates = recall_fault_candidates(session, query_text, terms)
        record_fault_chain_step(
            'fulltext_recall',
            recall_started,
            candidates=len(candidates),
            topK=int(fault_query_config()['limits']['candidateTopK']),
        )

        merge_started = time.perf_counter()
        candidates = list({item['id']: item for item in candidates}.values())
        if fmea_only:
            # Within the scoped index, an exact name must survive the expansion
            # limit even when many products share the fault's subject.
            full_name = query_text.strip().casefold()
            exact = [item for item in candidates if text_value(item.get('name')).casefold() == full_name]
            candidates = exact or candidates
        candidates.sort(key=lambda item: (
            -float(item.get('entityEntryPriority', 0.0)),
            -float(item.get('hybridRecallScore', 0.0)),
            -float(item.get('subjectMatchScore', 0.0)),
            item.get('name', ''),
        ))
        candidates = prioritize_explicit_entity_candidates(query_text, candidates)
        entry_limit = int(fault_query_config()['limits']['expansionEntryLimit'])
        entries = candidates[:entry_limit]
        record_fault_chain_step(
            'candidate_merge',
            merge_started,
            candidates=len(candidates),
            entries=len(entries),
        )
        if not entries:
            return [], {'nodes': [], 'edges': []}

        graph, path_count = fetch_local_fault_subgraph(session, entries)

    sort_started = time.perf_counter()
    for candidate in entries:
        candidate_graph = focus_fault_chain_graph(graph, str(candidate.get('id') or ''))
        metadata = subgraph_metadata(candidate_graph)
        candidate['faultChainSubgraph'] = metadata
        completeness = float(metadata['completeness'])
        related_coverage = related_query_coverage_score(
            query_text,
            str(candidate.get('id') or ''),
            candidate_graph,
        )
        candidate['relatedQueryCoverage'] = round(related_coverage, 6)
        direct_coverage = direct_query_coverage_score(query_text, candidate)
        candidate['directQueryCoverage'] = round(direct_coverage, 6)
        visible_coverage = visible_query_coverage_score(query_text, candidate)
        candidate['visibleQueryCoverage'] = round(visible_coverage, 6)
        candidate['faultChainScore'] = min(
            1.0,
            float(candidate.get('hybridRecallScore', 0.0)) * 0.42
            + float(candidate.get('subjectMatchScore', 0.0)) * 0.2
            + float(candidate.get('entityEntryPriority', 0.0)) * 0.22
            + related_coverage * 0.1
            + completeness * 0.06,
        )
        relevance = final_relevance_score(query_text, candidate)
        penalty = unrelated_candidate_penalty(query_text, candidate)
        candidate['finalRelevanceScore'] = round(relevance, 6)
        candidate['unrelatedPenalty'] = round(penalty, 6)
        candidate['faultChainScore'] = max(0.0, candidate['faultChainScore'] - penalty)
        candidate['score'] = confidence_ratio_to_percent(
            1.0 if candidate.get('exactTextMatch') else min(candidate['faultChainScore'], 0.99)
        )
    # Interactive queries use displayed confidence first. Inference keeps the
    # product context ahead of similarly named faults in unrelated equipment.
    def rank_key(item):
        confidence = () if fmea_only or for_fta else (-top_match_confidence(query_text, item),)
        return (
            *confidence,
            *(direction * float(item.get(field, 0.0)) for field, direction in FAULT_CHAIN_RANK_CRITERIA),
            item.get('name', ''),
            item['id'],
        )

    entries.sort(key=rank_key)
    # FMEA reads its own local context for the selected machine or system.
    if not fmea_only:
        with get_driver().session(database=database) as session:
            focused = build_fault_chain_for_focus(session, entries[0], query_text, for_fta=for_fta)
            if for_fta:
                graph = focused
    record_fault_chain_step('candidate_sort', sort_started, candidates=len(entries), paths=path_count)
    return entries, graph


def fetch_fault_chain_for_node(
    node_id: str,
    query_text: str = '',
) -> tuple[dict[str, Any] | None, dict[str, list[dict[str, Any]]]]:
    with get_driver().session(database=get_database()) as session:
        record = session.run(
            '''
            MATCH (node) WHERE elementId(node) = $nodeId
            RETURN elementId(node) AS id, labels(node)[0] AS label, properties(node) AS props
            ''',
            nodeId=node_id,
        ).single()
        if not record:
            return None, {'nodes': [], 'edges': []}
        node = build_node_view(dict(record))
        display_graph = build_fault_chain_for_focus(session, node, query_text)
    return node, display_graph


def commit_graph_edit(database, action, write):
    """Called under graph_operation_lock, shared with builds, rollback and save-as."""
    with ATTRIBUTE_MATERIALIZE_LOCK, get_driver().session(database=database) as session:
        with session.begin_transaction() as tx:
            edit = GraphEdit(tx)
            node_id = write(tx, edit)
            changes = edit.changes()
            if not changes['nodes'] and not changes['relationships']:
                tx.rollback()
                return node_id
            primary = next((item for item in changes['nodes'] if item['id'] == node_id), None)
            if primary is None:
                primary = changes['nodes'][0] if changes['nodes'] else {}
            node = primary.get('after') or primary.get('before') or {}
            properties = node.get('properties', {})
            title = {'create': '新增节点', 'update': '修改节点', 'delete': '删除节点'}[action]
            user = getattr(g, 'auth_user', None) if has_request_context() else None
            payload = {
                'sourceType': 'manual', 'action': action,
                'title': f"{title} · {properties.get('name', '')}",
                'operator': (user or {}).get('username', ''),
                'ontologyId': properties.get('ontology_id'),
                'ontologyVersion': properties.get('ontology_version'),
            }
            if edit.ontology:
                payload['ontology'] = edit.ontology
            try:
                record_triple_version(
                    payload, {'graph_edit': changes}, history_path=graph_version_history_path(database),
                    max_versions=None, commit=tx.commit,
                )
            except (OSError, ValueError) as exc:
                log.exception('graph.edit_version_failed')
                raise ValueError('图谱版本保存失败，请检查历史文件和磁盘空间。') from exc
    log.info('graph.edited', extra={'details': {
        'graph': database, 'action': action, 'nodes_changed': len(changes['nodes']),
        'relationships_changed': len(changes['relationships']),
    }})
    touch_graph(database)
    return node_id


def create_ontology_graph_node(payload: dict[str, Any]) -> dict[str, Any]:
    name = str(payload.get('name') or '').strip()
    if not name:
        raise ValueError('节点名称不能为空。')
    links = payload.get('relations', [])
    if not isinstance(links, list) or any(not isinstance(link, dict) for link in links):
        raise ValueError('关联关系格式无效。')

    database = request_graph_database()
    ontology_id = payload.get('ontologyId')
    version = payload.get('ontologyVersion')
    type_id = payload.get('nodeTypeId')
    with graph_operation_lock(database):
        graph = fetch_graph_from_neo4j(materialize_attributes=False)
        catalog, _ = current_graph_ontology_catalog(graph, read_graph_version_records(database), database)
        ontology = next((item for item in catalog if item['id'] == ontology_id and item['version'] == version), None)
        if not ontology:
            raise ValueError('当前图谱的本体或版本已变更，请刷新后重试。')
        node_type = next((item for item in ontology['nodeTypes'] if item['id'] == type_id), None)
        if not node_type:
            raise ValueError('节点类型不属于当前本体。')

        relation_types = {item['id']: item for item in ontology['relationTypes']}
        node_label = quote_cypher_identifier(node_type['name'])
        properties = {
            'id': 'manual-' + uuid4().hex,
            'name': name,
            'source_type': 'manual',
            'created_from': 'manual_ontology',
        }
        if ontology_id != OBSERVED_ONTOLOGY_ID:
            properties.update(ontology_id=ontology_id, ontology_version=version, ontology_type_id=type_id)
        properties['searchText'] = build_search_text(properties, node_type['name'])

        def write_node(tx, edit):
            if ontology_id != OBSERVED_ONTOLOGY_ID:
                edit.ontology = ontology
            node_id = tx.run(
                f'MERGE (node:{node_label} {{id: $id}}) '
                'ON CREATE SET node += $properties, node.updated_at = datetime() '
                'RETURN elementId(node) AS id',
                id=properties['id'], properties=properties,
            ).single()['id']

            edit.watch(node_id, created=True, relationships=True)
            seen_links = set()
            for link in links:
                relation_id = str(link.get('relationId') or '').strip()
                related_id = str(link.get('nodeId') or '').strip()
                direction = link.get('direction')
                relation = relation_types.get(relation_id)
                if not related_id or not relation or direction not in ('outgoing', 'incoming'):
                    raise ValueError('请选择本体定义的关系、方向和关联节点。')
                own_end, related_end = ('sourceType', 'targetType') if direction == 'outgoing' else ('targetType', 'sourceType')
                other = tx.run(
                    'MATCH (other) WHERE elementId(other) = $id '
                    'RETURN elementId(other) AS id, labels(other)[0] AS label, properties(other) AS props',
                    id=related_id,
                ).single()
                if (
                    relation[own_end] != type_id
                    or not other
                    or graph_node_ontology_type(build_node_view(other), catalog) != (ontology_id, relation[related_end])
                ):
                    raise ValueError('关联节点类型或关系方向与本体定义不一致。')
                link_key = (relation_id, related_id, direction)
                if link_key in seen_links:
                    raise ValueError('请移除重复的关联关系。')
                seen_links.add(link_key)

                source_id, target_id = (node_id, related_id) if direction == 'outgoing' else (related_id, node_id)
                relation_label = quote_cypher_identifier(relation['name'])
                written = tx.run(
                    'MATCH (source) WHERE elementId(source) = $sourceId '
                    'MATCH (target) WHERE elementId(target) = $targetId '
                    f'MERGE (source)-[link:{relation_label}]->(target) '
                    'SET link.created_from = $createdFrom, link.ontology_relation_id = $relationId '
                    'RETURN count(link) AS count',
                    sourceId=source_id, targetId=target_id, createdFrom='manual_ontology',
                    relationId=relation_id if ontology_id != OBSERVED_ONTOLOGY_ID else None,
                ).single()
                if not written or written['count'] != 1:
                    raise ValueError('关联节点已变更，请刷新后重试。')
            return node_id

        node_id = commit_graph_edit(database, 'create', write_node)
        return {'nodeId': node_id, 'graph': build_graph_payload()}


def create_business_node(payload: dict[str, Any]) -> dict[str, Any]:
    if 'ontologyId' in payload:
        return create_ontology_graph_node(payload)

    node_kind = str(payload.get('type') or payload.get('nodeType') or '').strip()
    name = str(payload.get('name') or '').strip()
    parent_id = str(payload.get('parentId') or '').strip()
    relation_label = str(payload.get('relationType') or payload.get('relation') or '').strip()

    if node_kind not in {'属性值', '故障现象'}:
        raise ValueError('只能新增“属性值”或“故障现象”类型节点。')
    if not name:
        raise ValueError('节点名称不能为空。')
    if not parent_id:
        raise ValueError('新增节点必须选择所属节点，不能创建孤立节点。')

    def write_legacy(session, edit):
        parent_record = session.run(
            'MATCH (parent) WHERE elementId(parent) = $parentId RETURN elementId(parent) AS id, labels(parent)[0] AS label, properties(parent) AS props',
            parentId=parent_id,
        ).single()
        if not parent_record:
            raise ValueError('未找到所属节点。')
        parent_record_dict = dict(parent_record)
        parent = build_node_view(parent_record_dict)
        parent_props = parent_record_dict.get('props') or {}
        parent_identity = str(parent_props.get('id') or parent_id).strip()

        if node_kind == '属性值':
            if parent.get('level') != '单机级故障模式':
                raise ValueError('属性值必须绑定到单机级故障模式节点。')
            spec = RELATION_OPERATION_SPECS.get(relation_label)
            if not spec:
                raise ValueError('请选择属性值对应的关系类型。')
            node_label = spec['node_label']
            db_relation = spec['label']
            key = ''
        else:
            if not is_failure_mode_node(parent):
                raise ValueError('故障现象必须绑定到故障模式节点。')
            node_label = phenomenon_label_for_parent(parent.get('level', ''))
            db_relation = '有'
            key = f'{node_label}:{parent_identity}:{db_relation}:{name}'

        created_id = ''
        if node_kind == '属性值':
            edit.watch(parent_id)
            append_fault_property_value(session, parent_id, db_relation, name)
        else:
            node_label_ref = quote_cypher_identifier(node_label)
            relation_ref = quote_cypher_identifier(db_relation)
            existing = session.run(
                f'MATCH (node:{node_label_ref} {{key: $key}}) RETURN elementId(node) AS id', key=key,
            ).single()
            if existing:
                edit.watch(existing['id'], relationships=True)
            created = session.run(
                f'''
                MATCH (parent)
                WHERE elementId(parent) = $parentId
                MERGE (node:{node_label_ref} {{key: $key}})
                  ON CREATE SET node.created_from = 'manual',
                                node.source_type = 'manual'
                SET node.name = $name,
                    node.searchText = $searchText,
                    node.updated_at = datetime()
                MERGE (parent)-[rel:{relation_ref}]->(node)
                  ON CREATE SET rel.created_from = 'manual'
                RETURN elementId(node) AS id
                ''',
                parentId=parent_id,
                key=key,
                name=name,
                searchText=build_search_text({'name': name}, node_label),
            ).single()
            created_id = created['id'] if created else ''
            if not existing:
                edit.watch(created_id, created=True, relationships=True)
        return created_id or parent_id

    database = request_graph_database()
    with graph_operation_lock(database):
        action = 'update' if node_kind == '属性值' else 'create'
        created_id = commit_graph_edit(database, action, write_legacy)
        graph = build_graph_payload()
    if node_kind == '属性值':
        created_id = find_related_attribute_node_id(parent_id, RELATION_OPERATION_SPECS[relation_label]['label'], graph) or ''
    return {'nodeId': created_id, 'graph': graph}


def editable_node_record(session: Any, node_id: str) -> dict[str, Any]:
    record = session.run(
        'MATCH (node) WHERE elementId(node) = $nodeId '
        'RETURN elementId(node) AS id, labels(node)[0] AS label, properties(node) AS props',
        nodeId=node_id,
    ).single()
    if not record or is_ontology_placeholder_record(dict(record)):
        raise ValueError('未找到所选节点，请刷新后重试。')
    return dict(record)


def editable_node_attribute_definitions(node: dict[str, Any], database: str) -> list[dict[str, Any]]:
    versions = read_graph_version_records(database)
    catalog = []
    if not (node.get('ontologyId') and isinstance(node.get('ontologyVersion'), int) and node['ontologyVersion'] > 0):
        graph = fetch_graph_from_neo4j(materialize_attributes=False)
        catalog, _ = current_graph_ontology_catalog(graph, versions, database)
    return graph_node_attribute_definitions(node, versions, catalog)


def editable_graph_node(node_id: str) -> dict[str, Any]:
    database = request_graph_database()
    with graph_operation_lock(database), get_driver().session(database=database) as session:
        record = editable_node_record(session, node_id)
        node = build_node_view(record)
        props = record['props']
        definitions = editable_node_attribute_definitions(node, database)
        fields = []
        for definition in definitions:
            name = definition['name']
            key = stored_attribute_property_key(name, props, definitions)
            value = props.get(key)
            fields.append({
                **definition, 'kind': attribute_value_kind(definition['type']),
                'value': str(value) if type(value) in {int, float} else value if isinstance(value, (str, bool)) else None,
            })
        return {'nodeId': node_id, 'name': node['name'], 'attributes': fields}


def is_legacy_attribute_value_node(node: dict[str, Any], props: dict[str, Any]) -> bool:
    return is_attribute_value_node(node) and not props.get('ontology_type_id') and props.get('created_from') != 'manual_ontology'


def update_business_node(node_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not ('name' in payload or 'attributes' in payload):
        raise ValueError('请提交需要修改的节点名称或属性。')
    changes = payload.get('attributes', {})
    if not isinstance(changes, dict):
        raise ValueError('属性值必须按属性名称提交。')
    database = request_graph_database()

    def update(tx, edit):
        record = editable_node_record(tx, node_id)
        node = build_node_view(record)
        props = record['props']
        name = payload.get('name', node['name'])
        if not isinstance(name, str) or not name.strip():
            raise ValueError('节点名称不能为空。')
        name = name.strip()
        definitions = editable_node_attribute_definitions(node, database) if changes else []
        patch = attribute_patch(changes, definitions, props)
        if name == node['name'] and all(
            type(props.get(key)) is type(value) and props.get(key) == value for key, value in patch.items()
        ):
            return node_id
        edit.watch(node_id)
        if name != node['name'] and is_legacy_attribute_value_node(node, props):
            old_values = normalize_property_values(props.get('value_list') or node['name'])
            new_values = parse_property_value_input(name)
            replace_attribute_value_in_parent_properties(tx, node_id, old_values, new_values, edit)
            if 'value_list' in props:
                patch['value_list'] = new_values
        patch['name'] = name
        patch['searchText'] = build_search_text({**props, **patch}, str(record['label'] or ''))
        # Old table imports could store a declared attribute as the unprefixed timestamp key.
        keep_legacy_timestamp = (
            bool(props.get('ontology_type_id')) and props.get('source_type') == 'table'
            and type(props.get('updated_at')) in {str, int, float, bool} and 'updated_at' not in patch
        )
        updated = tx.run(
            'MATCH (node) WHERE elementId(node) = $nodeId SET node += $patch '
            'SET node.updated_at = CASE WHEN $keepLegacyTimestamp THEN node.updated_at ELSE datetime() END '
            'RETURN elementId(node) AS id',
            nodeId=node_id,
            patch=patch,
            keepLegacyTimestamp=keep_legacy_timestamp,
        ).single()
        if not updated:
            raise ValueError('未找到需要修改的节点，请刷新后重试。')
        return node_id

    with graph_operation_lock(database):
        commit_graph_edit(database, 'update', update)
        return {'nodeId': node_id, 'graph': build_graph_payload()}


def delete_business_node(node_id: str) -> dict[str, Any]:
    database = request_graph_database()

    def delete(tx, edit):
        record = editable_node_record(tx, node_id)
        edit.watch(node_id, relationships=True)
        node = build_node_view(record)
        props = record['props']
        if is_legacy_attribute_value_node(node, props):
            values = normalize_property_values(props.get('value_list') or node['name'])
            replace_attribute_value_in_parent_properties(tx, node_id, values, [], edit)
        summary = tx.run('MATCH (node) WHERE elementId(node) = $nodeId DETACH DELETE node', nodeId=node_id).consume()
        if not summary.counters.nodes_deleted:
            raise ValueError('未找到需要删除的节点，请刷新后重试。')
        return node_id

    with graph_operation_lock(database):
        commit_graph_edit(database, 'delete', delete)
        return {'nodeId': node_id, 'graph': build_graph_payload()}


def phenomenon_label_for_parent(parent_level: str) -> str:
    if '组件级' in parent_level:
        return '组件级故障现象'
    if '系统级' in parent_level:
        return '系统级故障现象'
    if '总体级' in parent_level:
        return '总体级故障现象'
    return '单机级故障现象'


def find_related_attribute_node_id(parent_id: str, relation_label: str, graph: dict[str, list[dict[str, Any]]]) -> str | None:
    relation_type = normalize_relation_type(relation_label)
    expected_label = RELATION_LABELS.get(relation_type, relation_label)
    node_ids = {node['id'] for node in graph['nodes'] if is_attribute_value_node(node)}
    for edge in graph['edges']:
        if edge.get('from') == parent_id and edge.get('to') in node_ids and edge.get('label') == expected_label:
            return str(edge.get('to') or '')
    return None


def is_attribute_value_node(node: dict[str, Any]) -> bool:
    level = str(node.get('level') or '')
    label = str(node.get('label') or '')
    return level in SUPPORT_LEVELS and '故障现象' not in level and (
        level in {'属性', '属性值', *ATTRIBUTE_PROPERTY_NAMES}
        or label in {'Attribute', 'ATTRIBUTE', '属性', '属性值', *ATTRIBUTE_PROPERTY_NAMES}
    )


def normalize_property_values(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    normalized: list[str] = []
    for item in values:
        text = str(item or '').strip()
        if text and text not in normalized:
            normalized.append(text)
    return normalized


def parse_property_value_input(value: Any) -> list[str]:
    if isinstance(value, list):
        return normalize_property_values(value)
    text = str(value or '').strip()
    if not text:
        return []
    parts = re.split(r'\s*/\s*|[；;，,、]\s*', text)
    values = [part.strip() for part in parts if part and part.strip()]
    return normalize_property_values(values or [text])


def set_fault_property_values(session: Any, fault_id: str, property_name: str, values: list[str]) -> None:
    prop_ref = quote_cypher_identifier(property_name)
    if not values:
        session.run(
            f'MATCH (fault) WHERE elementId(fault) = $faultId REMOVE fault.{prop_ref}',
            faultId=fault_id,
        ).consume()
        return
    next_value: Any = values[0] if len(values) == 1 else values
    session.run(
        f'MATCH (fault) WHERE elementId(fault) = $faultId SET fault.{prop_ref} = $value',
        faultId=fault_id,
        value=next_value,
    ).consume()


def append_fault_property_value(session: Any, fault_id: str, property_name: str, value: str) -> None:
    record = session.run(
        'MATCH (fault) WHERE elementId(fault) = $faultId RETURN properties(fault) AS props',
        faultId=fault_id,
    ).single()
    props = record['props'] if record else {}
    values = normalize_property_values((props or {}).get(property_name))
    text = str(value or '').strip()
    if text and text not in values:
        values.append(text)
    set_fault_property_values(session, fault_id, property_name, values)


def attribute_parent_records(session: Any, node_id: str) -> list[dict[str, Any]]:
    return session.run(
        '''
        MATCH (fault)-[rel]->(node)
        WHERE elementId(node) = $nodeId
          AND any(label IN labels(fault) WHERE label IN ['单机级故障模式', 'UnitFailureMode'])
        RETURN elementId(fault) AS faultId, type(rel) AS relation, properties(fault) AS props
        ''',
        nodeId=node_id,
    ).data()


def replace_attribute_value_in_parent_properties(session, node_id, old_values, new_values, edit):
    for record in attribute_parent_records(session, node_id):
        relation = normalize_relation_type(record.get('relation', ''))
        property_name = RELATION_LABELS.get(relation, record.get('relation', ''))
        if property_name not in ATTRIBUTE_PROPERTY_NAMES:
            continue
        values = normalize_property_values(record['props'].get(property_name))
        removed = old_values
        if len(old_values) == 1 and old_values[0] not in values:
            removed = parse_property_value_input(old_values[0])
        remaining = [value for value in values if value not in removed]
        edit.watch(record['faultId'])
        set_fault_property_values(session, record['faultId'], property_name, normalize_property_values([*remaining, *new_values]))


def layout_position(label: str, name: str) -> tuple[float, float]:
    column = LABEL_COLUMNS.get(label, 96)
    seed = sum(ord(ch) for ch in f'{label}:{name}')
    return float(column), float((seed % 84) + 8)


def shorten(name: str) -> str:
    return name if len(name) <= 8 else f'{name[:8]}…'

def build_hierarchy_tree(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, dict[str, list[dict[str, Any]]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for node in nodes:
        group = LEVEL_GROUP.get(node['level'], '其他')
        grouped[group][node['level']][str(node.get('owner', '')).strip()].append(node)

    tree: list[dict[str, Any]] = []
    for group_name, levels in grouped.items():
        group_children: list[dict[str, Any]] = []
        ordered_levels = sorted(levels.items(), key=lambda item: (LEVEL_ORDER.get(item[0], 999), item[0]))
        for level_name, owners in ordered_levels:
            level_children: list[dict[str, Any]] = []
            for owner, owner_nodes in sorted(owners.items(), key=lambda item: item[0]):
                sorted_nodes = sorted(owner_nodes, key=lambda item: item['name'])
                if not owner or owner in {'???', '\u672a\u5206\u7c7b', '???'}:
                    level_children.extend({'id': item['id'], 'name': item['name']} for item in sorted_nodes)
                else:
                    level_children.append({
                        'id': f'owner::{level_name}::{owner}',
                        'name': owner,
                        'children': [{'id': item['id'], 'name': item['name']} for item in sorted_nodes],
                    })
            if len(ordered_levels) == 1 and level_name == group_name:
                group_children.extend(level_children)
            else:
                group_children.append({'id': f'level::{level_name}', 'name': level_name, 'children': level_children})
        tree.append({'id': f'group::{group_name}', 'name': group_name, 'children': group_children})

    tree.sort(key=lambda item: (GROUP_ORDER.get(item['name'], 999), item['name']))
    return tree


def tree_node_sort_key(node: dict[str, Any]) -> tuple[Any, ...]:
    return (
        LEVEL_ORDER.get(node.get('level', ''), 999),
        str(node.get('owner', '')).strip(),
        node.get('name', ''),
    )


def build_ontology_tree(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not nodes:
        return []

    del edges

    grouped_by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        grouped_by_label[str(node.get('label', node.get('level', '其他')))].append(node)

    def make_leaf(node: dict[str, Any]) -> dict[str, Any]:
        return {
            'id': node['id'],
            'name': node['name'],
            'level': node.get('level', ''),
        }

    def make_owner_group(display_level: str, owner: str, owner_nodes: list[dict[str, Any]]) -> dict[str, Any]:
        sorted_nodes = sorted(owner_nodes, key=tree_node_sort_key)
        return {
            'id': f'ontology::owner::{display_level}::{owner}',
            'name': owner,
            'level': display_level,
            'meta': f'共 {len(sorted_nodes)} 个实例',
            'children': [make_leaf(node) for node in sorted_nodes],
        }

    tree: list[dict[str, Any]] = []
    ordered_labels = sorted(
        grouped_by_label.items(),
        key=lambda item: (
            LEVEL_ORDER.get(item[1][0].get('level', item[0]), 999),
            item[1][0].get('level', item[0]),
            item[0],
        ),
    )

    for raw_label, label_nodes in ordered_labels:
        sorted_nodes = sorted(label_nodes, key=tree_node_sort_key)
        display_level = sorted_nodes[0].get('level', raw_label)
        owner_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for node in sorted_nodes:
            owner = str(node.get('owner', '')).strip()
            owner_buckets[owner].append(node)

        children: list[dict[str, Any]] = []
        for owner, owner_nodes in sorted(owner_buckets.items(), key=lambda item: (item[0] == '', item[0], tree_node_sort_key(item[1][0]))):
            if not owner or owner in {'???', '未分类'}:
                children.extend(make_leaf(node) for node in owner_nodes)
                continue

            if len(owner_nodes) == 1:
                children.extend(make_leaf(node) for node in owner_nodes)
                continue

            children.append(make_owner_group(display_level, owner, owner_nodes))

        tree.append({
            'id': f'ontology::class::{raw_label}',
            'name': display_level,
            'meta': f'共 {len(sorted_nodes)} 个实例',
            'children': children,
        })

    return tree


def rank_nodes(query_text: str, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return rank_nodes_with_project_bert(query_text, nodes)


def query_evidence_node_ids(
    query_texts: list[str],
    nodes: list[dict[str, Any]],
    limit: int | None = None,
) -> set[str]:
    effective_limit = limit or int(fault_query_config()['limits']['candidateTopK'])
    ranked = sorted(
        (
            (
                keyword_query_node_score(query_texts, node),
                fuzzy_query_node_score(query_texts, node),
                str(node.get('id', '')),
            )
            for node in nodes
            if node.get('id')
        ),
        key=lambda item: (-max(item[0], item[1] * 0.8), -item[0], -item[1], item[2]),
    )
    return {
        node_id
        for keyword_score, fuzzy_score, node_id in ranked[:max(1, effective_limit)]
        if keyword_score >= 0.25 or fuzzy_score >= 0.5
    }


def directly_related_node_ids(
    node_ids: set[str],
    graph: dict[str, list[dict[str, Any]]],
) -> set[str]:
    related_ids: set[str] = set()
    for edge in graph['edges']:
        source_id = str(edge.get('from', ''))
        target_id = str(edge.get('to', ''))
        if source_id in node_ids:
            related_ids.add(target_id)
        if target_id in node_ids:
            related_ids.add(source_id)
    return related_ids


def ontology_rewrite_candidates(
    nodes: list[dict[str, Any]],
    query_texts: list[str] | None = None,
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        groups[fault_chain_node_category(node)].append(node)

    candidates: list[dict[str, Any]] = []
    for semantic_role, role_nodes in sorted(groups.items()):
        ranked_nodes = sorted(
            role_nodes,
            key=lambda node: (
                -query_text_overlap_score(query_texts or [], node),
                str(node.get('name', '')),
            ),
        )
        examples = unique_non_empty_texts([str(node.get('name', '')) for node in ranked_nodes], limit=6)
        candidates.append({
            'id': f'semantic-role::{semantic_role}',
            'name': semantic_role,
            'level': semantic_role,
            'owner': '',
            'rawText': '；'.join(examples),
            'key': semantic_role,
        })
    return candidates


def query_text_overlap_score(query_texts: list[str], node: dict[str, Any]) -> float:
    node_values = unique_non_empty_texts([
        str(node.get('name', '')),
        str(node.get('alias', '')),
        str(node.get('owner', '')),
        str(node.get('rawText', '')),
        str(node.get('description', '')),
        str(node.get('key', '')),
    ], limit=6)
    best_score = 0.0
    for query_text in query_texts:
        query_value = compact_exact_text(query_text)
        if not query_value:
            continue
        query_grams = text_bigrams(query_value)
        for node_value in node_values:
            compact_node_value = compact_exact_text(node_value)
            if not compact_node_value:
                continue
            if compact_node_value in query_value or query_value in compact_node_value:
                best_score = max(best_score, 2.0 + min(len(compact_node_value), len(query_value)) / 100)
                continue
            node_grams = text_bigrams(compact_node_value)
            if query_grams and node_grams:
                best_score = max(best_score, len(query_grams & node_grams) / len(node_grams))
    return best_score


def fuzzy_query_node_score(query_texts: list[str], node: dict[str, Any]) -> float:
    node_values = unique_non_empty_texts([
        str(node.get('name', '')),
        str(node.get('alias', '')),
        str(node.get('owner', '')),
        str(node.get('rawText', '')),
        str(node.get('description', '')),
        str(node.get('key', '')),
    ], limit=6)
    best_score = 0.0
    for query_text in query_texts:
        query_value = compact_exact_text(query_text)
        if not query_value:
            continue
        for node_value in node_values:
            compact_node_value = compact_exact_text(node_value)
            if compact_node_value:
                best_score = max(best_score, SequenceMatcher(None, query_value, compact_node_value).ratio())
    return best_score


def keyword_query_node_score(query_texts: list[str], node: dict[str, Any]) -> float:
    overlap = query_text_overlap_score(query_texts, node)
    if overlap >= 2.0:
        return 1.0
    return max(0.0, min(1.0, overlap))


def text_bigrams(text: str) -> set[str]:
    value = compact_exact_text(text)
    if len(value) < 2:
        return {value} if value else set()
    return {value[index:index + 2] for index in range(len(value) - 1)}


def build_related_semantic_texts(graph: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    node_map = {str(node.get('id', '')): node for node in graph['nodes'] if node.get('id')}
    related_texts: dict[str, list[str]] = defaultdict(list)
    for edge in graph['edges']:
        source_id = str(edge.get('from', ''))
        target_id = str(edge.get('to', ''))
        source = node_map.get(source_id)
        target = node_map.get(target_id)
        if not source or not target:
            continue

        relation = str(edge.get('label') or edge.get('relationType') or '').strip()
        source_name = str(source.get('name', '')).strip()
        target_name = str(target.get('name', '')).strip()
        compact_text = '；'.join(part for part in (source_name, relation, target_name) if part)
        detailed_text = '；'.join(part for part in (
            node_primary_semantic_text(source),
            f'关系：{relation}' if relation else '',
            node_primary_semantic_text(target),
        ) if part)
        edge_texts = unique_non_empty_texts([compact_text, detailed_text], limit=2)
        related_texts[source_id].extend(edge_texts)
        related_texts[target_id].extend(edge_texts)

    return {
        node_id: unique_non_empty_texts(texts, limit=len(texts))
        for node_id, texts in related_texts.items()
    }


OPEN_FAILURE_EXPANSIONS = (
    '一次打不开',
    '打不开',
    '无法打开',
    '不能打开',
    '开启失败',
    '开不了',
    '卡滞',
)

OPEN_DELAY_EXPRESSIONS = (
    '多次才能打开',
    '多次才打开',
    '多次打开才能打开',
    '多次开启才能打开',
    '多次启动才能打开',
    '需要多次才能打开',
    '需要多次打开',
    '反复打开才能打开',
    '反复开启才能打开',
    '反复启动才能打开',
    '打开困难',
    '开启困难',
    '启动困难',
    '不易打开',
)

VALVE_TERMS = ('阀', '阀门', '电磁阀', '单向阀')
ENGINE_TERMS = ('发动机', '引擎')
OPEN_SUBJECT_TERMS = VALVE_TERMS + ENGINE_TERMS

FAILURE_INTENT_TERMS = (
    '故障',
    '失效',
    '异常',
    '无法',
    '不能',
    '不起',
    '不动',
    '打不开',
    '一次打不开',
    '开不了',
    '卡滞',
    '困难',
    '多次',
    '反复',
)

QUERY_REWRITE_RULES = (
    ('多次才能打开', '一次打不开'),
    ('多次才打开', '一次打不开'),
    ('多次打开才能打开', '一次打不开'),
    ('多次开启才能打开', '一次打不开'),
    ('多次启动才能打开', '一次打不开'),
    ('需要多次才能打开', '一次打不开'),
    ('需要多次打开', '一次打不开'),
    ('反复打开才能打开', '一次打不开'),
    ('反复开启才能打开', '一次打不开'),
    ('反复启动才能打开', '一次打不开'),
    ('打开困难', '一次打不开'),
    ('开启困难', '一次打不开'),
    ('启动困难', '一次打不开'),
    ('不易打开', '一次打不开'),
    ('无法打开', '打不开'),
    ('不能打开', '打不开'),
    ('开不了', '打不开'),
    ('开启失败', '打不开'),
)


def expand_terms(query: str) -> list[str]:
    terms = {query}
    synonym_groups = [
        ('泄漏', '外漏', '渗漏', '漏液', '漏油'),
        ('软管', '摇摆软管'),
        ('动力下降', '推力下降', '压力下降', '比冲过小', '无推力'),
        ('姿态', '控制', '回位'),
        ('疲劳', '失稳'),
        ('结构破坏', '破坏'),
        OPEN_FAILURE_EXPANSIONS,
        OPEN_DELAY_EXPRESSIONS,
        VALVE_TERMS,
        ENGINE_TERMS,
    ]
    for group in synonym_groups:
        if any(term in query for term in group):
            terms.update(group)
    if is_open_failure_query(query):
        terms.update(OPEN_FAILURE_EXPANSIONS)
        terms.update(OPEN_DELAY_EXPRESSIONS)
    for size in (2, 3, 4):
        for index in range(len(query) - size + 1):
            segment = query[index:index + size]
            if segment.strip():
                terms.add(segment)
    return sorted(terms, key=len, reverse=True)


def normalize(text: str) -> str:
    value = str(text).lower().strip()
    replacements = {
        '渗漏': '泄漏',
        '外漏': '泄漏',
        '漏液': '泄漏',
        '漏油': '泄漏',
        '推力波动': '动力下降',
        '动力波动': '动力下降',
        '无法打开': '打不开',
        '不能打开': '打不开',
        '开不了': '打不开',
        '开启失败': '打不开',
        '卡死': '卡滞',
        '阀门': '阀',
        '液氧阀': '阀',
        '氧阀': '阀',
    }
    replacements.update(dict(QUERY_REWRITE_RULES))
    for source, target in sorted(replacements.items(), key=lambda item: len(item[0]), reverse=True):
        value = value.replace(source, target)
    return value


def is_open_failure_query(query: str) -> bool:
    return (
        any(term in query for term in OPEN_FAILURE_EXPANSIONS)
        or any(term in query for term in OPEN_DELAY_EXPRESSIONS)
    ) and any(term in query for term in OPEN_SUBJECT_TERMS)


def query_variants(query_text: str) -> list[str]:
    raw = str(query_text).lower().strip()
    normalized = normalize(raw)
    variants = {raw, normalized}

    for source, target in sorted(QUERY_REWRITE_RULES, key=lambda item: len(item[0]), reverse=True):
        if source in raw:
            variants.add(raw.replace(source, target))
            variants.add(target)
        if source in normalized:
            variants.add(normalized.replace(source, target))
            variants.add(target)

    if any(term in normalized for term in OPEN_DELAY_EXPRESSIONS) or '一次打不开' in normalized:
        variants.add(normalized.replace('一次打不开', '打不开'))
        for subject in OPEN_SUBJECT_TERMS:
            if subject in normalized:
                variants.add(f'{subject}打不开')
                variants.add(f'{subject}一次打不开')

    return sorted((item for item in variants if item), key=len, reverse=True)


def expanded_query_terms(variants: list[str]) -> set[str]:
    terms: set[str] = set()
    for variant in variants:
        terms.update(expand_terms(variant))
    return {term for term in terms if term}


def has_failure_intent(variants: list[str]) -> bool:
    return any(any(term in variant for term in FAILURE_INTENT_TERMS) for variant in variants)


def node_corpus(node: dict[str, Any]) -> str:
    return normalize(' '.join(str(node.get(field, '')) for field in ('name', 'owner', 'rawText', 'key', 'level', 'label')))


def ngrams(text: str) -> set[str]:
    value = normalize(text)
    grams: set[str] = set()
    for size in (2, 3, 4):
        for index in range(len(value) - size + 1):
            segment = value[index:index + size]
            if segment.strip():
                grams.add(segment)
    return grams


def rank_nodes_with_semantic_fallback(
    query_text: str,
    nodes: list[dict[str, Any]],
    allowed_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    candidates = semantic_candidate_pool(nodes, allowed_ids)
    if not candidates:
        return []
    return rank_nodes_with_project_bert(query_text, candidates)


def semantic_candidate_pool(nodes: list[dict[str, Any]], allowed_ids: set[str] | None = None) -> list[dict[str, Any]]:
    allowed = [
        node for node in nodes
        if (allowed_ids is None or node.get('id') in allowed_ids)
    ]
    return sorted(allowed, key=query_candidate_sort_key)


def unique_non_empty_texts(values: list[str], limit: int = 8) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value or '').strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def llm_rewrite_query_texts(query_text: str, candidates: list[dict[str, Any]]) -> list[str]:
    if not is_llm_query_enabled():
        set_llm_trace({
            'enabled': False,
            'called': False,
            'rewriteSource': 'input',
            'fallback': 'input-query',
        })
        return [query_text]

    llm_candidates = llm_candidate_pool(candidates)
    if not llm_candidates:
        set_llm_trace({
            'enabled': True,
            'called': False,
            'rewriteSource': 'input',
            'fallback': 'input-query',
            'error': '没有可供大模型参考的图谱文本，已直接使用原始问题做 BERT 匹配',
        })
        return [query_text]

    try:
        set_llm_trace({
            'enabled': True,
            'called': True,
            'model': get_llm_model(),
            'candidateCount': len(llm_candidates),
            'rewriteSource': 'llm',
        })
        payload = call_query_rewrite_llm(query_text, llm_candidates)
    except Exception as exc:
        set_llm_trace({
            'enabled': True,
            'called': True,
            'model': get_llm_model(),
            'candidateCount': len(llm_candidates),
            'rewriteSource': 'input',
            'fallback': 'input-query',
            'error': f'大模型改写失败，已直接使用原始问题做 BERT 匹配：{exc}',
        })
        return [query_text]

    rewrites = parse_llm_rewrite_texts(payload)
    if not rewrites:
        update_llm_trace({
            'rewriteSource': 'input',
            'fallback': 'input-query',
            'selection': payload,
            'error': '大模型未返回可用改写，已直接使用原始问题做 BERT 匹配',
        })
        return [query_text]

    query_texts = unique_non_empty_texts([query_text, *rewrites])
    update_llm_trace({
        'rewriteSource': 'llm',
        'rewrites': rewrites,
        'rewriteCount': len(rewrites),
        'reason': payload.get('reason'),
    })
    return query_texts


def parse_llm_rewrite_texts(payload: dict[str, Any]) -> list[str]:
    raw_values = payload.get('rewrites')
    if not isinstance(raw_values, list):
        single = raw_values if isinstance(raw_values, str) else payload.get('canonicalQuery') or payload.get('rewrite')
        raw_values = [single] if single else []
    return unique_non_empty_texts([str(item) for item in raw_values if item], limit=6)


def bert_query_texts(query_text: str, candidates: list[dict[str, Any]]) -> list[str]:
    return llm_rewrite_query_texts(query_text, candidates)


def compact_exact_text(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '').strip().lower())


def node_exact_texts(node: dict[str, Any]) -> list[str]:
    fields = ('name', 'rawText', 'key')
    return unique_non_empty_texts([str(node.get(field, '')) for field in fields], limit=6)


def query_exactly_matches_node(query_texts: list[str], node: dict[str, Any]) -> bool:
    query_values = {compact_exact_text(text) for text in query_texts if compact_exact_text(text)}
    node_values = {compact_exact_text(text) for text in node_exact_texts(node) if compact_exact_text(text)}
    return bool(query_values & node_values)


def semantic_confidence_ratio(value: Any, exact_match: bool = False) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        score = 0.0
    score = max(0.0, min(1.0, score))
    if not exact_match:
        score = min(score, 0.99)
    return score


def confidence_ratio_to_percent(value: float) -> int:
    return max(1, min(100, int(round(value * 100))))


def bounded_percent_score(value: Any, exact_match: bool = False) -> int:
    try:
        score = int(round(float(value)))
    except (TypeError, ValueError):
        score = 0
    upper_bound = 100 if exact_match else 99
    return max(1, min(upper_bound, score))


def rank_nodes_with_project_bert(
    query_text: str,
    candidates: list[dict[str, Any]],
    related_texts_by_node: dict[str, list[str]] | None = None,
    prepared_query_texts: list[str] | None = None,
) -> list[dict[str, Any]]:
    encoder = get_project_bert_encoder()
    if not encoder:
        message = 'BERT 模型未加载，故障链查询已停止：请检查 FAULT_QUERY_BERT_MODEL 或本地 bert-base-chinese 模型文件。'
        update_llm_trace({'semanticFallback': 'bert-error', 'error': message})
        raise FaultQueryBertError(message)

    tokenizer, model, device, source = encoder
    selected_candidates = candidates
    if not selected_candidates:
        return []
    query_texts = prepared_query_texts or bert_query_texts(query_text, selected_candidates)
    node_texts = [node_primary_semantic_text(node) for node in selected_candidates]
    object_texts = [node_object_semantic_text(node) for node in selected_candidates]
    related_texts: list[str] = []
    related_ranges: list[tuple[int, int]] = []
    for node in selected_candidates:
        start = len(related_texts)
        related_texts.extend((related_texts_by_node or {}).get(str(node.get('id', '')), []))
        related_ranges.append((start, len(related_texts)))
    texts = [*query_texts, *node_texts, *object_texts, *related_texts]

    try:
        import torch

        embeddings = encode_with_project_bert(tokenizer, model, device, texts)
        query_count = len(query_texts)
        if embeddings.size(0) != len(texts):
            message = 'BERT 向量输出数量异常，故障链查询已停止。'
            update_llm_trace({'semanticFallback': 'bert-error', 'semanticModel': source, 'error': message})
            raise FaultQueryBertError(message)
        query_embeddings = embeddings[:query_count]
        node_embeddings = embeddings[query_count:query_count + len(selected_candidates)]
        object_start = query_count + len(selected_candidates)
        object_end = object_start + len(selected_candidates)
        object_embeddings = embeddings[object_start:object_end]
        related_embeddings = embeddings[object_end:]
        node_score_matrix = torch.matmul(node_embeddings, query_embeddings.T)
        object_score_matrix = torch.matmul(object_embeddings, query_embeddings.T) if object_embeddings.size(0) else None
        related_score_matrix = torch.matmul(related_embeddings, query_embeddings.T) if related_embeddings.size(0) else None
        node_scores, node_query_indexes = torch.max(node_score_matrix, dim=1)
        if object_score_matrix is not None and object_score_matrix.size(0):
            object_scores, _ = torch.max(object_score_matrix, dim=1)
        else:
            object_scores = torch.zeros(len(selected_candidates))
        related_scores = torch.zeros(len(selected_candidates))
        related_query_indexes = torch.zeros(len(selected_candidates), dtype=torch.long)
        related_text_indexes = [-1] * len(selected_candidates)
        if related_score_matrix is not None and related_score_matrix.size(0):
            for index, (start, end) in enumerate(related_ranges):
                if start >= end:
                    continue
                flat_index = int(torch.argmax(related_score_matrix[start:end]).item())
                text_offset, query_index = divmod(flat_index, query_count)
                related_scores[index] = related_score_matrix[start + text_offset, query_index]
                related_query_indexes[index] = query_index
                related_text_indexes[index] = start + text_offset
    except FaultQueryBertError:
        raise
    except Exception as exc:
        message = f'BERT 向量匹配失败，故障链查询已停止：{exc}'
        update_llm_trace({'semanticFallback': 'bert-error', 'semanticModel': source, 'error': message})
        raise FaultQueryBertError(message) from exc

    ranked: list[dict[str, Any]] = []
    for index, node in enumerate(selected_candidates):
        node_score = float(node_scores[index])
        object_score = float(object_scores[index]) if index < len(object_scores) else 0.0
        related_score = float(related_scores[index]) if index < len(related_scores) else 0.0
        query_overlap_score = query_text_overlap_score(query_texts, node)
        related_weight = 0.9 if query_overlap_score >= 0.25 else 0.65
        related_combination_score = related_score * related_weight + node_score * (1.0 - related_weight)
        use_related_score = related_combination_score > node_score
        matched_query_index = related_query_indexes[index] if use_related_score else node_query_indexes[index]
        matched_query_text = query_texts[int(matched_query_index)] if int(matched_query_index) < len(query_texts) else query_text
        matched_related_index = related_text_indexes[index]
        matched_related_text = related_texts[matched_related_index] if matched_related_index >= 0 else ''
        exact_match = query_exactly_matches_node([query_text], node)
        raw_node_score = 1.0 if exact_match else node_score
        raw_semantic_score = 1.0 if exact_match else max(node_score, related_combination_score)
        final_semantic_score = semantic_confidence_ratio(raw_semantic_score, exact_match)
        keyword_score = keyword_query_node_score(query_texts, node)
        fuzzy_score = fuzzy_query_node_score(query_texts, node)
        hybrid_score = 1.0 if exact_match else (
            final_semantic_score * 0.72
            + keyword_score * 0.18
            + fuzzy_score * 0.10
        )
        final_hybrid_score = semantic_confidence_ratio(hybrid_score, exact_match)
        semantic_score = confidence_ratio_to_percent(final_hybrid_score)
        ranked.append({
            **node,
            'score': semantic_score,
            'semanticScore': semantic_score,
            'nodeSemanticScore': round(semantic_confidence_ratio(raw_node_score, exact_match), 6),
            'bertNodeSemanticScore': round(node_score, 6),
            'objectSemanticScore': round(semantic_confidence_ratio(object_score, exact_match), 4),
            'relatedSemanticScore': round(semantic_confidence_ratio(related_score), 6),
            'relatedCombinationScore': round(semantic_confidence_ratio(related_combination_score), 6),
            'queryOverlapScore': round(query_overlap_score, 6),
            'combinedSemanticScore': round(final_semantic_score, 6),
            'keywordMatchScore': round(keyword_score, 6),
            'fuzzyMatchScore': round(fuzzy_score, 6),
            'hybridRecallScore': round(final_hybrid_score, 6),
            'matchedRelatedText': matched_related_text if use_related_score else '',
            'matchedQueryText': matched_query_text,
            'queryRewrites': query_texts,
            'exactTextMatch': exact_match,
            'rankSource': 'bert',
            'semanticMatchSource': 'related-combination' if use_related_score else 'node',
        })

    ranked.sort(key=lambda item: (-item['hybridRecallScore'], -item['combinedSemanticScore'], item['name']))
    if ranked:
        update_llm_trace({'semanticFallback': 'bert', 'semanticModel': source})
    return ranked


@lru_cache(maxsize=1)
def get_project_bert_encoder() -> tuple[Any, Any, str, str]:
    try:
        import torch
        from kg_tool.text_runtime import prepare_text_transformers

        prepare_text_transformers()
        from transformers import AutoModel, AutoTokenizer
    except Exception as exc:
        raise FaultQueryBertError(
            f'BERT 依赖未安装或不可导入：{exc}。请在启动 Flask 的同一个 Python 环境中安装 backend/requirements.txt。'
        ) from exc

    source = resolve_project_bert_source()
    if not source:
        raise FaultQueryBertError(
            f'未找到 BERT 模型目录。当前 FAULT_QUERY_BERT_MODEL={os.environ.get("FAULT_QUERY_BERT_MODEL", "")!r}，'
            f'默认查找 {PROJECT_ROOT / "models" / DEFAULT_BERT_MODEL_NAME}。'
        )

    try:
        tokenizer = AutoTokenizer.from_pretrained(source, local_files_only=True)
        model_kwargs: dict[str, Any] = {'local_files_only': True}
        if (Path(source) / 'pytorch_model.bin').exists():
            model_kwargs['use_safetensors'] = False
        model = AutoModel.from_pretrained(source, **model_kwargs)
        device = os.environ.get('FAULT_QUERY_BERT_DEVICE', '').strip() or ('cuda' if torch.cuda.is_available() else 'cpu')
        model = model.to(device)
        model.eval()
        return tokenizer, model, device, source
    except Exception as exc:
        raise FaultQueryBertError(f'BERT 模型加载失败：source={source}，error={exc}') from exc


def resolve_project_bert_source() -> str | None:
    configured = os.environ.get('FAULT_QUERY_BERT_MODEL', '').strip()
    for candidate in fault_query_bert_candidates(configured):
        if candidate and candidate.exists():
            return str(candidate)

    for model_name in (configured, DEFAULT_BERT_MODEL_NAME):
        snapshot = resolve_huggingface_snapshot(model_name)
        if snapshot:
            return str(snapshot)

    bundled_model = extract_bundled_bert_model()
    return str(bundled_model) if bundled_model else None


def fault_query_bert_candidates(configured: str = '') -> list[Path]:
    candidates: list[Path] = []
    if configured:
        configured_path = Path(configured)
        candidates.append(configured_path if configured_path.is_absolute() else PROJECT_ROOT / configured_path)
    candidates.extend([
        PROJECT_ROOT / 'models' / DEFAULT_BERT_MODEL_NAME,
        PROJECT_ROOT / 'fknow' / 'models' / DEFAULT_BERT_MODEL_NAME,
    ])
    return candidates


def describe_bert_source(path: Path) -> dict[str, Any]:
    required_files = ['config.json', 'vocab.txt']
    weight_files = ['pytorch_model.bin', 'model.safetensors']
    return {
        'path': str(path),
        'exists': path.exists(),
        'isDir': path.is_dir(),
        'requiredFiles': {name: (path / name).exists() for name in required_files},
        'weightFiles': {name: (path / name).exists() for name in weight_files},
        'hasWeights': any((path / name).exists() for name in weight_files),
    }


def dependency_status(module_name: str) -> dict[str, Any]:
    try:
        module = __import__(module_name)
        return {
            'ok': True,
            'version': str(getattr(module, '__version__', 'unknown')),
            'file': str(getattr(module, '__file__', '')),
        }
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}


def bert_diagnostics(load_model: bool = False) -> dict[str, Any]:
    configured = os.environ.get('FAULT_QUERY_BERT_MODEL', '').strip()
    candidates = fault_query_bert_candidates(configured)
    resolved_source = resolve_project_bert_source()
    torch_status = dependency_status('torch')
    transformers_status = dependency_status('transformers')
    diagnostics: dict[str, Any] = {
        'ok': False,
        'message': '',
        'pythonExecutable': sys.executable,
        'pythonVersion': sys.version,
        'projectRoot': str(PROJECT_ROOT),
        'cwd': str(Path.cwd()),
        'env': {
            'FAULT_QUERY_BERT_MODEL': configured,
            'FAULT_QUERY_BERT_DEVICE': os.environ.get('FAULT_QUERY_BERT_DEVICE', '').strip(),
            'FAULT_QUERY_BERT_MAX_LENGTH': os.environ.get('FAULT_QUERY_BERT_MAX_LENGTH', '').strip(),
            'FAULT_QUERY_BERT_BATCH_SIZE': os.environ.get('FAULT_QUERY_BERT_BATCH_SIZE', '').strip(),
        },
        'dependencies': {
            'torch': torch_status,
            'transformers': transformers_status,
        },
        'candidates': [describe_bert_source(path) for path in candidates],
        'resolvedSource': resolved_source or '',
        'loadRequested': load_model,
    }

    if not torch_status.get('ok') or not transformers_status.get('ok'):
        diagnostics['message'] = 'BERT 依赖未安装或不可导入，请检查 Flask 启动所用 Python 环境。'
        return diagnostics

    if not resolved_source:
        diagnostics['message'] = '未找到 BERT 模型目录，请检查 FAULT_QUERY_BERT_MODEL 或 models/bert-base-chinese。'
        return diagnostics

    source_info = describe_bert_source(Path(resolved_source))
    diagnostics['resolvedSourceFiles'] = source_info
    missing_required = [name for name, exists in source_info['requiredFiles'].items() if not exists]
    if missing_required or not source_info['hasWeights']:
        diagnostics['message'] = f"BERT 模型文件不完整，缺少：{', '.join(missing_required) or '权重文件 pytorch_model.bin/model.safetensors'}。"
        return diagnostics

    if load_model:
        try:
            _, _, device, source = get_project_bert_encoder()
            diagnostics['device'] = device
            diagnostics['resolvedSource'] = source
        except FaultQueryBertError as exc:
            diagnostics['message'] = str(exc)
            diagnostics['traceback'] = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            return diagnostics
        except Exception as exc:
            diagnostics['message'] = f'BERT 诊断加载失败：{exc}'
            diagnostics['traceback'] = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            return diagnostics

    diagnostics['ok'] = True
    diagnostics['message'] = 'BERT 配置检查通过。' if not load_model else 'BERT 模型加载成功。'
    return diagnostics


def resolve_huggingface_snapshot(model_name: str) -> Path | None:
    if not model_name or any(separator in model_name for separator in ('\\', '/')) and Path(model_name).exists():
        return None
    snapshot_root = Path.home() / '.cache' / 'huggingface' / 'hub' / f"models--{model_name.replace('/', '--')}" / 'snapshots'
    if not snapshot_root.exists():
        return None
    snapshots = sorted(path for path in snapshot_root.iterdir() if path.is_dir())
    return snapshots[-1] if snapshots else None


def extract_bundled_bert_model() -> Path | None:
    target = PROJECT_ROOT / 'models' / DEFAULT_BERT_MODEL_NAME
    if (target / 'config.json').exists() and (target / 'vocab.txt').exists():
        return target

    archive = PROJECT_ROOT / 'fknow.zip'
    if not archive.exists():
        return None

    prefix = f'fknow/models/{DEFAULT_BERT_MODEL_NAME}/'
    target_root = target.resolve()
    try:
        with zipfile.ZipFile(archive) as zip_file:
            members = [info for info in zip_file.infolist() if info.filename.startswith(prefix) and not info.is_dir()]
            if not members:
                return None
            target.mkdir(parents=True, exist_ok=True)
            for info in members:
                relative_name = info.filename[len(prefix):]
                if not relative_name:
                    continue
                destination = (target / relative_name).resolve()
                if target_root not in destination.parents and destination != target_root:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with zip_file.open(info) as source_file, destination.open('wb') as target_file:
                    shutil.copyfileobj(source_file, target_file)
    except Exception:
        return None

    return target if (target / 'config.json').exists() and (target / 'vocab.txt').exists() else None


def encode_with_project_bert(tokenizer: Any, model: Any, device: str, texts: list[str]) -> Any:
    import torch
    import torch.nn.functional as functional

    max_length = max(16, int(os.environ.get('FAULT_QUERY_BERT_MAX_LENGTH', '160')))
    batch_size = max(1, int(os.environ.get('FAULT_QUERY_BERT_BATCH_SIZE', '16')))
    batches = []
    with torch.inference_mode():
        for offset in range(0, len(texts), batch_size):
            encoded = tokenizer(
                texts[offset:offset + batch_size],
                padding=True,
                truncation=True,
                max_length=max_length,
                return_tensors='pt',
            )
            encoded = {key: value.to(device) for key, value in encoded.items()}
            outputs = model(**encoded)
            mask = encoded['attention_mask'].unsqueeze(-1).expand(outputs.last_hidden_state.size()).float()
            pooled = (outputs.last_hidden_state * mask).sum(dim=1) / torch.clamp(mask.sum(dim=1), min=1e-9)
            batches.append(functional.normalize(pooled, p=2, dim=1).cpu())
    return torch.cat(batches, dim=0) if batches else torch.empty((0, 0))


def node_semantic_text(node: dict[str, Any]) -> str:
    return '；'.join(part for part in (node_primary_semantic_text(node), node_object_semantic_text(node)) if part)


def node_primary_semantic_text(node: dict[str, Any]) -> str:
    fields = ('name', 'level', 'rawText', 'key', 'status', 'description', 'label')
    return '；'.join(str(node.get(field, '')).strip() for field in fields if str(node.get(field, '')).strip())


def node_object_semantic_text(node: dict[str, Any]) -> str:
    fields = ('owner',)
    return '；'.join(str(node.get(field, '')).strip() for field in fields if str(node.get(field, '')).strip())


def set_llm_trace(trace: dict[str, Any]) -> None:
    if has_request_context():
        g.llm_trace = trace


def update_llm_trace(updates: dict[str, Any]) -> None:
    if not has_request_context():
        return
    trace = dict(getattr(g, 'llm_trace', {'enabled': is_llm_query_enabled(), 'called': False}))
    trace.update(updates)
    g.llm_trace = trace


def get_llm_trace() -> dict[str, Any]:
    if not has_request_context():
        return {'enabled': is_llm_query_enabled(), 'called': False}
    return getattr(g, 'llm_trace', {'enabled': is_llm_query_enabled(), 'called': False})


def log_query_backend_strategy(query_text: str, best_node: dict[str, Any] | None = None) -> None:
    exact = bool(best_node and best_node.get('rankSource') == 'exact-name')
    strategy = 'exact-name' if exact else f'fulltext+keyword+fuzzy index={FAULT_SEARCH_INDEX_NAME}'
    best_name = best_node.get('name', '') if best_node else ''
    best_score = top_match_score(query_text, best_node) if best_node else ''
    index_score = best_node.get('indexScore', '') if best_node else ''
    keyword_score = best_node.get('keywordMatchScore', '') if best_node else ''
    fuzzy_score = best_node.get('fuzzyMatchScore', '') if best_node else ''
    print(
        f"[FaultQuery] query={query_text!r} strategy={strategy} "
        f"best={best_name!r} score={best_score} "
        f"indexScore={index_score} keywordScore={keyword_score} fuzzyScore={fuzzy_score}",
        flush=True,
    )


def log_runtime_config() -> None:
    log.info('system.started', extra={'details': {'offline': offline_enabled()}})
    bert_source = resolve_project_bert_source()
    llm_state = 'enabled' if is_llm_query_enabled() else 'disabled'
    users = auth_users()
    editor = next((user for user in users.values() if user['role'] == 'editor'), None)
    viewer = next((user for user in users.values() if user['role'] == 'viewer'), None)
    print(
        "[Startup] Fault query logging enabled. "
        f"Python={sys.executable} "
        f"offline={offline_enabled()} "
        f"LLM={llm_state} model={get_llm_model()} base={get_llm_base_url()} "
        f"BERT={bert_source or 'not found'} "
        f"database={get_database() or '(no graph selected)'}",
        flush=True,
    )
    print(
        "[Startup] Authentication enabled. "
        f"editor={editor['username'] if editor else 'not configured'} "
        f"viewer={viewer['username'] if viewer else 'not configured'} "
        f"sessionHours={AUTH_SESSION_MAX_AGE // 3600} "
        f"secureCookie={auth_cookie_secure()} "
        f"persistentSecret={bool(os.environ.get('AUTH_SECRET_KEY', '').strip())}",
        flush=True,
    )
    if not get_database():
        return
    try:
        started = time.perf_counter()
        ensure_fault_search_index()
        print(
            f"[Startup] Fault search index ready. "
            f"index={FAULT_SEARCH_INDEX_NAME} cost={(time.perf_counter() - started) * 1000:.1f}ms",
            flush=True,
        )
    except Exception as exc:
        log.exception('startup.search_index_failed')
        print(f"[Startup] Fault search index unavailable: {exc}", flush=True)


def is_llm_query_enabled() -> bool:
    enabled = os.environ.get('FAULT_QUERY_LLM_ENABLED', '').strip().lower()
    if enabled in {'0', 'false', 'no', 'off'}:
        return False
    if enabled and enabled not in {'1', 'true', 'yes', 'on'}:
        return False
    base_url = get_llm_base_url()
    if not url_allowed_in_offline(base_url):
        return False
    return bool(base_url and get_llm_model())


def get_llm_base_url() -> str:
    return (
        os.environ.get('FAULT_QUERY_LLM_BASE_URL', '').strip()
        or os.environ.get('QWEN3_BASE_URL', '').strip()
        or os.environ.get('DASHSCOPE_BASE_URL', '').strip()
        or DEFAULT_LOCAL_LLM_BASE_URL
    )


def get_llm_api_key() -> str:
    explicit_key = (
        os.environ.get('FAULT_QUERY_LLM_API_KEY', '').strip()
        or os.environ.get('QWEN3_API_KEY', '').strip()
    )
    if explicit_key:
        return explicit_key
    if 'dashscope' in get_llm_base_url().lower():
        return os.environ.get('DASHSCOPE_API_KEY', '').strip()
    return ''


def get_llm_model() -> str:
    return (
        os.environ.get('FAULT_QUERY_LLM_MODEL', '').strip()
        or os.environ.get('QWEN3_MODEL', '').strip()
        or os.environ.get('DASHSCOPE_MODEL', '').strip()
        or DEFAULT_LOCAL_LLM_MODEL
    )


def llm_candidate_pool(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(nodes, key=query_candidate_sort_key)


def call_query_rewrite_llm(query_text: str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    base_url = get_llm_base_url().rstrip('/')
    if not url_allowed_in_offline(base_url):
        raise RuntimeError(f'离线模式禁止访问公网大模型接口：{base_url}')
    url = base_url if base_url.endswith('/chat/completions') else f'{base_url}/chat/completions'
    timeout = float(os.environ.get('FAULT_QUERY_LLM_TIMEOUT', '4'))
    api_key = get_llm_api_key()
    model = get_llm_model()
    candidate_payload = [{
        'id': item['id'],
        'name': item['name'],
        'level': item.get('level', ''),
        'owner': item.get('owner', ''),
        'rawText': item.get('rawText', ''),
        'key': item.get('key', ''),
    } for item in candidates]

    prompt = (
        '你是故障知识图谱查询语义转写器，不负责选择节点、排序或打分。'
        '请根据候选图谱文本的 name、rawText、key、level、owner 的命名结构，'
        '把用户口语化问题改写成 1 到 6 个更可能出现在图谱节点中的表达方式。'
        '改写应尽量短并接近图谱中的节点名称；不要偏向任何节点类型；不要输出候选节点 ID；不要做最终匹配。'
        '例如“发动机多次才能打开”可改写为“发动机一次起动失败”“发动机一次打不开”“一次起动失败”。'
        '只输出 JSON：{"rewrites":["..."],"reason":"..."}。'
    )
    payload = {
        'model': model,
        'temperature': float(os.environ.get('FAULT_QUERY_LLM_TEMPERATURE', '0.7')),
        'messages': [
            {'role': 'system', 'content': prompt},
            {'role': 'user', 'content': json.dumps({'query': query_text, 'candidates': candidate_payload}, ensure_ascii=False)},
        ],
    }
    if os.environ.get('QWEN3_ENABLE_THINKING', '').strip().lower() in {'1', 'true', 'yes', 'on'}:
        payload['enable_thinking'] = True
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = {'Content-Type': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    req = urlrequest.Request(
        url,
        data=body,
        headers=headers,
        method='POST',
    )
    with urlrequest.urlopen(req, timeout=timeout) as response:
        data = json.loads(response.read().decode('utf-8'))
    content = data.get('choices', [{}])[0].get('message', {}).get('content', '')
    return parse_llm_json(content)


def parse_llm_json(content: str) -> dict[str, Any]:
    value = str(content).strip()
    if value.startswith('```'):
        value = re.sub(r'^```(?:json)?\s*', '', value)
        value = re.sub(r'\s*```$', '', value)
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        match = re.search(r'\{.*\}', value, flags=re.S)
        if not match:
            return {}
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return {}


def load_local_env() -> None:
    candidates = [
        Path(__file__).resolve().with_name('.env'),
        Path(__file__).resolve().parent.parent / '.env',
    ]
    for env_path in candidates:
        if not env_path.exists():
            continue
        for raw_line in env_path.read_text(encoding='utf-8').splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip().lstrip('\ufeff')
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def build_top_matches(query_text: str, ranked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    matches = sorted(ranked, key=lambda item: -top_match_confidence(query_text, item))[:FAULT_TOP_MATCH_LIMIT]
    if not matches:
        return []

    top_matches: list[dict[str, Any]] = []
    for index, item in enumerate(matches, start=1):
        score = top_match_score(query_text, item)
        match = {
            'rank': index,
            'id': item['id'],
            'name': item['name'],
            'level': item.get('level', ''),
            'owner': item.get('owner', ''),
            'score': score,
            'confidence': top_match_confidence(query_text, item),
            'matchedKeywords': matched_terms(query_text, item),
        }
        if item.get('rankSource') == 'exact-name':
            match['ranking'] = {'method': 'exact-name'}
        elif all(field in item for field, _direction in FAULT_CHAIN_RANK_CRITERIA):
            match['ranking'] = {
                'method': 'fault-chain',
                **{field: item[field] for field, _direction in FAULT_CHAIN_RANK_CRITERIA},
            }
        top_matches.append(match)
    return top_matches


def top_match_score(query_text: str, item: dict[str, Any]) -> int:
    exact_match = bool(item.get('exactTextMatch')) or query_exactly_matches_node([query_text], item)
    return bounded_percent_score(item.get('score', 0), exact_match)


def top_match_confidence(query_text: str, item: dict[str, Any]) -> float:
    exact_match = bool(item.get('exactTextMatch')) or query_exactly_matches_node([query_text], item)
    if item.get('rankSource') == 'bert':
        try:
            node_score = max(0.0, float(
                item.get(
                    'faultChainScore',
                    item.get('hybridRecallScore', item.get('combinedSemanticScore', item.get('nodeSemanticScore', 0.0))),
                )
            ))
        except (TypeError, ValueError):
            node_score = 0.0
        confidence = round(semantic_confidence_ratio(node_score, exact_match) * 100, 1)
        return max(1, min(100, confidence))
    try:
        confidence = round(float(item.get('score', 0) or 0), 1)
    except (TypeError, ValueError):
        confidence = 0.0
    if not exact_match:
        confidence = min(confidence, 99.0)
    return max(1, min(100, confidence))


def query_candidate_sort_key(node: dict[str, Any]) -> tuple[Any, ...]:
    return (
        LEVEL_ORDER.get(node.get('level', ''), 999),
        node.get('owner', ''),
        node.get('name', ''),
    )


def is_failure_mode_node(node: dict[str, Any]) -> bool:
    return semantic_role_for_node(node) == 'fault_mode'


def fault_chain_node_category(node: dict[str, Any]) -> str:
    return semantic_role_for_node(node)


def is_query_chain_edge(edge: dict[str, Any]) -> bool:
    return relation_group_for_edge(edge) in set(fault_query_config()['allowedRelationGroups'])


def fault_chain_transition_allowed(source: dict[str, Any], target: dict[str, Any], edge: dict[str, Any]) -> bool:
    return is_query_chain_edge(edge)


def expand_fault_chain_subgraph(
    start_node: dict[str, Any],
    graph: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    config = fault_query_config()
    limits = config['limits']
    max_depth = int(limits['maxDepth'])
    max_edges_per_node = int(limits['maxEdgesPerNode'])
    max_nodes = int(limits['maxResultNodes'])
    max_edges = int(limits['maxResultEdges'])
    expected_roles = set(config['expectedSemanticRoles'])
    role_order = {
        role: index
        for index, role in enumerate([*config['expectedSemanticRoles'], 'function', 'other'])
    }
    node_map = {str(node.get('id', '')): node for node in graph['nodes']}
    adjacency: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for edge in graph['edges']:
        source = node_map.get(str(edge.get('from', '')))
        target = node_map.get(str(edge.get('to', '')))
        if not source or not target or not fault_chain_transition_allowed(source, target, edge):
            continue
        adjacency[source['id']].append((target['id'], edge))
        adjacency[target['id']].append((source['id'], edge))
    relation_weights = config['relationGroupWeights']
    for node_id in adjacency:
        adjacency[node_id].sort(key=lambda item: (
            -float(relation_weights.get(relation_group_for_edge(item[1]), 0.0)),
            str(item[1].get('label', '')),
            item[0],
        ))
        adjacency[node_id] = adjacency[node_id][:max_edges_per_node]

    start_id = str(start_node.get('id', ''))
    depths = {start_id: 0}
    selected_edges: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    queue: deque[str] = deque([start_id])
    while queue and len(depths) < max_nodes and len(selected_edges) < max_edges:
        current_id = queue.popleft()
        current_depth = depths[current_id]
        if current_depth >= max_depth:
            continue
        for neighbor_id, edge in adjacency.get(current_id, []):
            next_depth = current_depth + 1
            if neighbor_id not in depths:
                depths[neighbor_id] = next_depth
                queue.append(neighbor_id)
            if depths.get(neighbor_id, next_depth) <= max_depth:
                edge_key = (
                    str(edge.get('from', '')),
                    str(edge.get('to', '')),
                    str(edge.get('relationType', '')),
                    str(edge.get('label', '')),
                )
                selected_edges[edge_key] = edge
                if len(selected_edges) >= max_edges:
                    break

    nodes = [node_map[node_id] for node_id in depths if node_id in node_map]
    nodes.sort(key=lambda node: (
        depths.get(node['id'], max_depth + 1),
        role_order.get(fault_chain_node_category(node), 99),
        node.get('name', ''),
    ))
    node_ids = {node['id'] for node in nodes}
    edges = [
        edge for edge in selected_edges.values()
        if edge.get('from') in node_ids and edge.get('to') in node_ids
    ]
    edges.sort(key=lambda edge: (
        min(depths.get(str(edge.get('from', '')), 99), depths.get(str(edge.get('to', '')), 99)),
        str(edge.get('label', '')),
        str(edge.get('from', '')),
        str(edge.get('to', '')),
    ))
    categories = {fault_chain_node_category(node) for node in nodes}
    completeness = len(categories & expected_roles) / max(1, len(expected_roles))
    average_depth = sum(depths.values()) / max(1, len(depths))
    relation_group_scores = [
        float(relation_weights.get(relation_group_for_edge(edge), 0.0))
        for edge in edges
    ]
    return {
        'nodes': nodes,
        'edges': edges,
        'nodeIds': [node['id'] for node in nodes],
        'categories': sorted(categories, key=lambda category: role_order.get(category, 99)),
        'completeness': round(completeness, 6),
        'averageDepth': round(average_depth, 6),
        'relationGroupScore': round(
            sum(relation_group_scores) / max(1, len(relation_group_scores)),
            6,
        ),
    }


def fault_chain_type_priority(node: dict[str, Any]) -> float:
    weights = fault_query_config()['semanticRoleWeights']
    return float(weights.get(fault_chain_node_category(node), weights.get('other', 0.5)))


def rerank_fault_chain_candidates(
    query_text: str,
    ranked: list[dict[str, Any]],
    graph: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    config = fault_query_config()
    entry_limit = int(config['limits']['expansionEntryLimit'])
    reranked: list[dict[str, Any]] = []
    for item in ranked[:entry_limit]:
        subgraph = expand_fault_chain_subgraph(item, graph)
        recall_score = float(item.get('hybridRecallScore', item.get('combinedSemanticScore', 0.0)))
        completeness = float(subgraph['completeness'])
        relation_group_score = float(subgraph.get('relationGroupScore', 0.0))
        depth_penalty = min(0.08, float(subgraph['averageDepth']) * 0.025)
        keyword_coverage = float(item.get('keywordMatchScore', 0.0))
        final_score = (
            recall_score * 0.62
            + fault_chain_type_priority(item) * 0.10
            + completeness * 0.14
            + relation_group_score * 0.06
            + keyword_coverage * 0.08
            - depth_penalty
        )
        bounded_final_score = max(0.0, min(1.0, final_score))
        reranked.append({
            **item,
            'score': confidence_ratio_to_percent(
                semantic_confidence_ratio(bounded_final_score, bool(item.get('exactTextMatch')))
            ),
            'faultChainScore': round(bounded_final_score, 6),
            'pathCompleteness': round(completeness, 6),
            'relationGroupScore': round(relation_group_score, 6),
            'pathLengthPenalty': round(depth_penalty, 6),
            'faultChainSubgraph': subgraph,
        })

    reranked.sort(key=lambda item: (
        -item['faultChainScore'],
        -item.get('hybridRecallScore', 0.0),
        item.get('name', ''),
    ))
    return reranked + ranked[entry_limit:]


def collect_related(node_id: str, graph: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    node_map = {node['id']: node for node in graph['nodes']}
    related: list[dict[str, Any]] = []
    for edge in graph['edges']:
        if not is_fault_chain_edge(edge):
            continue
        if edge['from'] == node_id and edge['to'] in node_map:
            related.append({'direction': '输出', 'relation': edge['label'], 'target': node_map[edge['to']]})
        elif edge['to'] == node_id and edge['from'] in node_map:
            related.append({'direction': '输入', 'relation': edge['label'], 'target': node_map[edge['from']]})
    return related[:8]


def collect_related_from_subgraph(node_id: str, subgraph: dict[str, Any]) -> list[dict[str, Any]]:
    node_map = {node['id']: node for node in subgraph.get('nodes', [])}
    related: list[dict[str, Any]] = []
    for edge in subgraph.get('edges', []):
        if edge.get('from') == node_id and edge.get('to') in node_map:
            related.append({'direction': '输出', 'relation': edge.get('label', ''), 'target': node_map[edge['to']]})
        elif edge.get('to') == node_id and edge.get('from') in node_map:
            related.append({'direction': '输入', 'relation': edge.get('label', ''), 'target': node_map[edge['from']]})
    return related[:8]


def build_summary(node: dict[str, Any], related: list[dict[str, Any]]) -> str:
    if not related:
        return f"Neo4j 图数据库匹配到“{node['name']}”节点，当前没有抽取到更多直接关联关系。"
    fragments = [f"{item['direction']}{item['relation']}：{item['target']['name']}" for item in related[:4]]
    return f"Neo4j 图数据库匹配到“{node['name']}”（{node['level']}），相关关系包括：" + '；'.join(fragments) + '。'


def build_checks(related: list[dict[str, Any]]) -> list[str]:
    return [f"检查{item['direction']}{item['relation']}节点：{item['target']['name']}" for item in related[:6]]


def is_fault_chain_edge(edge: dict[str, Any]) -> bool:
    return (
        edge.get('relationType') in FAULT_CHAIN_RELATION_TYPES
        or edge.get('label') in FAULT_CHAIN_RELATION_LABELS
    )


def conclusion_stage_rank(node: dict[str, Any]) -> int:
    return fault_mode_level_rank(node)


def reachable_fault_nodes(
    start_id: str,
    adjacency: dict[str, list[str]],
    node_map: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    visited = {start_id}
    queue = deque([start_id])
    while queue:
        current_id = queue.popleft()
        for neighbor_id in adjacency.get(current_id, []):
            if neighbor_id in visited:
                continue
            visited.add(neighbor_id)
            neighbor = node_map.get(neighbor_id)
            if neighbor:
                result.append(neighbor)
                queue.append(neighbor_id)
    return result


def conclusion_display_name(node: dict[str, Any] | None, fallback: str = '') -> str:
    value = str((node or {}).get('name') or fallback).strip()
    return value.rstrip('。；;，,、.!！?？').strip() or fallback


def conclusion_sentence(
    focus_node: dict[str, Any],
    current_fault: dict[str, Any],
    causes: list[dict[str, Any]],
    phenomenon: dict[str, Any] | None,
    effect: dict[str, Any] | None,
) -> str:
    focus_role = semantic_role_for_node(focus_node)
    focus_name = conclusion_display_name(focus_node, '当前对象')
    current_name = conclusion_display_name(current_fault, '当前故障')
    has_leading_clause = False
    if causes:
        cause_names = list(dict.fromkeys(
            conclusion_display_name(cause, '前置故障') for cause in causes
        ))
        cause_text = '、'.join(f'“{name}”' for name in cause_names)
        if len(cause_names) > 1:
            cause_text += '等'
        if focus_role == 'entity':
            text = f'{cause_text}导致了“{focus_name}”的“{current_name}”故障'
        else:
            text = f'{cause_text}导致了“{current_name}”故障'
        has_leading_clause = True
    elif focus_role == 'entity':
        text = f'“{focus_name}”可能发生“{current_name}”故障'
        has_leading_clause = True
    else:
        text = f'“{current_name}”故障'

    if phenomenon:
        phenomenon_name = conclusion_display_name(phenomenon, '故障现象')
        text += f'，其故障现象表现为“{phenomenon_name}”'
        has_leading_clause = True
    if effect:
        effect_name = conclusion_display_name(effect, '后续故障')
        connector = '，后续可能导致' if has_leading_clause else '后续可能导致'
        text += f'{connector}“{effect_name}”'
    elif not causes and not phenomenon and focus_role != 'entity':
        text = f'查询命中“{current_name}”故障，当前图谱中未发现明确的前后级因果关系'
    return text.rstrip('。') + '。'


def build_fault_chain_conclusion(
    query_text: str,
    focus_node: dict[str, Any],
    chain: dict[str, Any],
) -> dict[str, str]:
    nodes = [node for node in chain.get('nodes', []) if isinstance(node, dict)]
    edges = [edge for edge in chain.get('edges', []) if isinstance(edge, dict)]
    node_map = {str(node.get('id') or ''): node for node in nodes if node.get('id')}
    focus_id = str(focus_node.get('id') or '')
    focus = node_map.get(focus_id, focus_node)

    if semantic_role_for_node(focus) == 'entity':
        direct_fault_ids = [
            str(node_id)
            for node_id in chain.get('directFaultNodeIds', [])
            if str(node_id) in node_map
        ]
        direct_faults = [node_map[node_id] for node_id in direct_fault_ids]
        if not direct_faults:
            direct_faults = [
                node
                for node_id, node in node_map.items()
                if node_id != focus_id and semantic_role_for_node(node) == 'fault_mode'
            ]
        names = list(dict.fromkeys(
            conclusion_display_name(node) for node in direct_faults if conclusion_display_name(node)
        ))
        if names:
            return {
                'text': f'“{conclusion_display_name(focus, "当前实体")}”直接关联的故障模式包括：'
                        + '、'.join(f'“{name}”' for name in names) + '。',
                'method': '规则',
            }
        return {
            'text': f'查询命中“{conclusion_display_name(focus, "当前实体")}”，当前图谱中未发现直接关联的故障模式。',
            'method': '规则',
        }

    primary_id = str(chain.get('primaryFaultNodeId') or '')
    primary_chain_ids = [
        str(node_id)
        for node_id in chain.get('primaryChainNodeIds', [])
        if str(node_id) in node_map
    ]
    if not primary_id and primary_chain_ids:
        primary_id = primary_chain_ids[0]
    if not primary_id:
        primary_id = primary_fault_anchor_id(
            {'nodes': nodes, 'edges': edges},
            focus_id,
            query_text,
        )
    if primary_id and primary_id not in primary_chain_ids:
        primary_chain_ids.insert(0, primary_id)

    current_fault = node_map.get(primary_id)
    if not current_fault and semantic_role_for_node(focus) == 'fault_mode':
        current_fault = focus
        primary_id = focus_id
        primary_chain_ids = [focus_id]
    if not current_fault:
        return {
            'text': f'查询命中“{conclusion_display_name(focus, "当前节点")}”，当前图谱中未发现可整理的故障链。',
            'method': '规则',
        }

    cause_ids = [
        str(node_id)
        for node_id in chain.get('focusCauseNodeIds', [])
        if str(node_id) in node_map
    ]
    if not cause_ids:
        cause_ids = [
            str(edge.get('from') or '')
            for edge in edges
            if relation_group_for_edge(edge) == 'causal_link'
            and str(edge.get('to') or '') == primary_id
            and str(edge.get('from') or '') not in primary_chain_ids
        ]
    causes = list({
        cause_id: node_map[cause_id]
        for cause_id in cause_ids
        if cause_id in node_map
    }.values())
    context_texts = [query_text, str(focus.get('name') or ''), str(current_fault.get('name') or '')]
    causes.sort(key=lambda item: (
        -keyword_query_node_score(context_texts, item),
        -query_subject_match_score(query_text, item),
        conclusion_stage_rank(item),
        str(item.get('name') or ''),
    ))
    effect = None
    if len(primary_chain_ids) > 1:
        effect = node_map.get(primary_chain_ids[-1])

    phenomenon = focus if semantic_role_for_node(focus) == 'phenomenon' else None
    if not phenomenon:
        for edge in edges:
            source = str(edge.get('from') or '')
            target = str(edge.get('to') or '')
            neighbor_id = target if source == primary_id else source if target == primary_id else ''
            neighbor = node_map.get(neighbor_id)
            if neighbor and semantic_role_for_node(neighbor) == 'phenomenon':
                phenomenon = neighbor
                break

    return {
        'text': conclusion_sentence(focus, current_fault, causes, phenomenon, effect),
        'method': '规则',
    }


def build_full_chain_reasoning(
    query_text: str,
    node: dict[str, Any],
    graph: dict[str, list[dict[str, Any]]],
    related: list[dict[str, Any]],
    subgraph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    chain = subgraph or expand_fault_chain_subgraph(node, graph)
    category_titles = {
        'entity': '实体对象',
        'fault_mode': '故障模式',
        'attribute': '属性要素',
        'attribute_value': '属性值',
        'phenomenon': '故障现象',
        'measure': '故障措施',
        'function': '功能',
        'other': '其他关联',
    }
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for chain_node in chain['nodes']:
        grouped[fault_chain_node_category(chain_node)].append(chain_node)

    configured_roles = list(fault_query_config()['expectedSemanticRoles'])
    role_order = {role: index for index, role in enumerate([*configured_roles, 'function', 'other'])}
    steps: list[dict[str, Any]] = []
    for category in sorted(grouped, key=lambda item: role_order.get(item, 99)):
        category_nodes = grouped[category]
        representative = node if any(item['id'] == node['id'] for item in category_nodes) else category_nodes[0]
        names = '、'.join(item['name'] for item in category_nodes[:4])
        steps.append({
            'stage': category_titles.get(category, category),
            'nodeId': representative['id'],
            'nodeName': representative['name'],
            'nodeLevel': representative['level'],
            'summary': f"{category_titles.get(category, category)}：{names}",
        })

    evidence: list[str] = []
    keywords = matched_terms(query_text, node)
    if keywords:
        evidence.append('搜索命中关键词：' + '、'.join(keywords))
    evidence.append(
        f"受限模板扩展：{len(chain['nodes'])} 个节点、{len(chain['edges'])} 条关系，"
        f"链路完整度 {round(float(chain['completeness']) * 100)}%。"
    )
    if related:
        evidence.append('直接关联节点：' + '；'.join(f"{item['target']['name']}（{item['relation']}）" for item in related[:4]))

    measures = [item['name'] for item in grouped.get('measure', [])]
    summary = (
        f"混合召回首先命中“{node['name']}”（{node['level']}），"
        f"随后按故障链模板扩展到 {len(chain['nodes'])} 个节点和 {len(chain['edges'])} 条关系。"
    )
    if measures:
        summary += ' 可参考措施：' + '、'.join(measures[:3]) + '。'

    checks = build_checks(related)
    for category in ('phenomenon', 'measure', 'attribute', 'attribute_value'):
        for item in grouped.get(category, [])[:2]:
            checks.append(f"复核{category_titles[category]}：{item['name']}")

    deduped_checks = list(dict.fromkeys(checks))
    return {
        'summary': summary,
        'checks': deduped_checks[:10],
        'pathNodeIds': chain['nodeIds'],
        'steps': steps,
        'evidence': evidence[:5],
    }


def matched_terms(query_text: str, node: dict[str, Any]) -> list[str]:
    variants = query_variants(query_text)
    display_terms = {
        '泄漏', '软管', '动力下降', '推力下降', '压力下降', '姿态', '控制', '回位',
        '疲劳', '失稳', '结构破坏', '破坏',
        *OPEN_FAILURE_EXPANSIONS,
        *OPEN_DELAY_EXPRESSIONS,
        *OPEN_SUBJECT_TERMS,
    }
    candidates = {
        candidate for candidate in expanded_query_terms(variants)
        if candidate in display_terms or candidate in variants or len(candidate) >= 5
    }
    terms: list[str] = []
    for _, node_field in QUERY_FIELDS.items():
        value = normalize(node.get(node_field, ''))
        for candidate in sorted(candidates, key=len, reverse=True):
            if candidate and any(candidate in variant for variant in variants) and candidate in value and candidate not in terms:
                terms.append(candidate)
    return terms[:6]


load_local_env()
app = create_app()


if __name__ == '__main__':
    debug_enabled = os.environ.get('FLASK_DEBUG', '').strip().lower() in {'1', 'true', 'yes', 'on'}
    flask_port = int(os.environ.get('FLASK_PORT', '5001'))
    log_runtime_config()
    app.run(host='0.0.0.0', port=flask_port, debug=debug_enabled, use_reloader=debug_enabled)
