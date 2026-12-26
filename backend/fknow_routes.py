from __future__ import annotations

import json
from typing import Any, Mapping

from flask import Flask, jsonify, request
from kg_tool.progress import report_stage
from kg_tool.versioning import VersionHistoryConflict
from backend.extraction_progress import stream_stages
from backend.system_log import log
from backend.version_compare import compare_kg_versions

from backend.demo_data import (
    get_entity_relation_schema,
    get_extraction_result,
    get_parse_configuration,
)
from backend.document_extract_service import (
    get_document_extraction_result,
    get_document_parse_configuration,
)
from backend.image_extract_service import (
    get_image_extraction_result,
    get_image_parse_configuration,
)
from backend.kg_pipeline_service import (
    build_kg_from_extraction_result_safe,
    kg_auto_build_enabled,
    list_kg_versions,
    rollback_latest_kg_version,
    save_kg_version_as_new_graph,
)
from backend.graph_registry import request_graph_database
from table_audit.metrics import evaluate_upload
from backend.ontology_table_service import (
    confirmed_operation,
    extract_table,
    preview_table,
    save_result,
    verify_preview,
)


def _link_knowledge(options: Mapping[str, Any]) -> bool:
    """Read the per-extraction choice from JSON or multipart form data."""
    value = options.get('linkKnowledge', True)
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {'true', 'false'}:
        return value.strip().lower() == 'true'
    raise ValueError('linkKnowledge 必须为 true 或 false。')


def register_fknow_routes(app: Flask) -> None:
    """Register the knowledge extraction routes from the fknow backend."""

    def with_kg_build(result: dict[str, Any], link_knowledge: bool) -> dict[str, Any]:
        enriched = {**result, 'linkKnowledge': link_knowledge}
        if kg_auto_build_enabled():
            enriched['kgBuild'] = build_kg_from_extraction_result_safe(enriched, link_knowledge=link_knowledge)
        return enriched

    @app.get('/api/schema')
    def fknow_schema() -> Any:
        return jsonify(get_entity_relation_schema())

    @app.route('/api/parse-preview', methods=['POST', 'OPTIONS'])
    def fknow_parse_preview() -> Any:
        if request.method == 'OPTIONS':
            return ('', 204)

        if request.content_type and 'multipart/form-data' in request.content_type:
            source_type = request.form.get('sourceType', 'document')
            primary_file = request.files.get('file')
            extra_file = request.files.get('extraFile')
            if primary_file is None or not primary_file.filename:
                return jsonify({'error': '缺少上传文件。'}), 400

            if source_type == 'document':
                try:
                    return jsonify(get_document_parse_configuration(primary_file.filename, primary_file.read()))
                except Exception as exc:
                    log.exception('preview.document_failed')
                    return jsonify({'error': str(exc)}), 400

            if source_type == 'image':
                try:
                    return jsonify(get_image_parse_configuration(primary_file.filename, primary_file.read()))
                except Exception as exc:
                    log.exception('preview.image_failed')
                    return jsonify({'error': str(exc)}), 400

            if source_type == 'table':
                try:
                    if not request.form.get('ontologyId'):
                        raise ValueError('请先选择已保存的本体。')
                    return jsonify(preview_table(
                        primary_file.filename, primary_file.read(), request.form['ontologyId'],
                        request_graph_database(), version=request.form.get('ontologyVersion', type=int),
                        sheet=request.form.get('sheet', ''), header_row=request.form.get('headerRow', 1),
                        header_depth=request.form.get('headerDepth', 1),
                    ))
                except Exception as exc:
                    log.exception('preview.table_failed')
                    return jsonify({'error': str(exc)}), 400

        payload = request.get_json(silent=True) or {}
        source_type = payload.get('sourceType', 'document')
        if source_type == 'table':
            return jsonify(error='请上传表格并选择本体后识别表头。'), 400
        file_name = payload.get('fileName', '')
        return jsonify(get_parse_configuration(source_type, file_name))

    @app.route('/api/extract', methods=['POST', 'OPTIONS'])
    def fknow_extract() -> Any:
        if request.method == 'OPTIONS':
            return ('', 204)

        multipart = request.mimetype == 'multipart/form-data'
        payload = request.form if multipart else (request.get_json(silent=True) or {})
        if not isinstance(payload, Mapping):
            return jsonify(error='无效的知识抽取请求。'), 400
        try:
            link_knowledge = _link_knowledge(payload)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

        if multipart:
            primary_file = request.files.get('file')
            if primary_file is None or not primary_file.filename:
                return jsonify({'error': '缺少上传文件。'}), 400
            # Flask closes the upload once the response starts streaming.
            return extract_uploaded(primary_file.filename, primary_file.read(), payload, link_knowledge)

        source_type = payload.get('sourceType', 'document')
        if source_type == 'table':
            return jsonify(error='表格抽取须上传文件并确认表头映射。'), 400
        file_name = payload.get('fileName', '')
        mappings = payload.get('mappings', [])
        return jsonify(with_kg_build(get_extraction_result(source_type, file_name, mappings), link_knowledge))

    @stream_stages
    def extract_uploaded(file_name, content, payload, link_knowledge):
        source_type = payload.get('sourceType', 'document')
        log.info('import.started', extra={'details': {
            'source': source_type if source_type in ('table', 'document', 'image') else 'unknown',
            'bytes': len(content), 'link_knowledge': link_knowledge,
        }})
        try:
            if source_type == 'document':
                report_stage('document')
                result = get_document_extraction_result(file_name, content)
                return jsonify(with_kg_build(result, link_knowledge))
            if source_type == 'image':
                report_stage('image')
                result = get_image_extraction_result(file_name, content)
                return jsonify(with_kg_build(result, link_knowledge))
            if source_type != 'table':
                raise ValueError('不支持的抽取类型。')
            if payload.get('confirmed') != 'true':
                raise ValueError('请先核对表头和关系映射，再点击“确认并抽取入库”。')
            report_stage('verify')
            token = payload.get('previewToken', '')
            snapshot = verify_preview(token, file_name, content, request_graph_database())
            mappings = json.loads(payload.get('mappings', '[]'))
            relations = json.loads(payload.get('relationMappings', '[]'))
            with confirmed_operation(token, mappings, relations, link_knowledge) as result_path:
                if result_path.exists():
                    report_stage('receipt')
                    return jsonify(json.loads(result_path.read_text(encoding='utf-8')))
                report_stage('table')
                result = extract_table(snapshot, content, mappings, relations)
                # 对原始抽取输出评分，不把历史图谱和后续知识连接算入本次结果。
                try:
                    metrics, reference = evaluate_upload(snapshot, content, mappings, relations, result)
                except Exception:
                    log.exception('import.table_evaluation_failed')
                    metrics = {'status': 'unavailable', 'precision': None}
                    reference = None
                result['linkKnowledge'] = link_knowledge
                result['kgBuild'] = build_kg_from_extraction_result_safe(
                    result, link_knowledge=link_knowledge, table_reference=reference,
                    graph_database=snapshot['graphDatabase'])
                result['extractionMetrics'] = metrics
                if result['kgBuild'].get('status') in {'ok', 'skipped'}:
                    result['tripleJsonPath'] = str(result_path.relative_to(result_path.parents[2])).replace('\\', '/')
                    save_result(result_path, result)
                return jsonify(result)
        except Exception as exc:
            log.exception('import.extraction_failed')
            return jsonify({'error': str(exc)}), 400

    @app.route('/api/kg/build', methods=['POST', 'OPTIONS'])
    def fknow_kg_build() -> Any:
        if request.method == 'OPTIONS':
            return ('', 204)

        return build_from_payload(request.get_json(silent=True) or {})

    @stream_stages
    def build_from_payload(payload):
        if not isinstance(payload, dict):
            return jsonify(error='无效的图谱构建请求。'), 400
        extraction_result = payload.get('extractionResult') if isinstance(payload.get('extractionResult'), dict) else payload
        try:
            link_knowledge = _link_knowledge(payload if 'linkKnowledge' in payload else extraction_result)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        result = build_kg_from_extraction_result_safe(
            extraction_result,
            link_knowledge=link_knowledge,
            neo4j_overrides=payload.get('neo4j') if isinstance(payload.get('neo4j'), dict) else None,
            record_version=payload.get('recordVersion', True),
        )
        status = 200 if result.get('status') in {'ok', 'skipped'} else 500
        return jsonify(result), status

    @app.get('/api/kg/versions')
    def fknow_kg_versions() -> Any:
        try:
            limit = int(request.args.get('limit', 10))
        except (TypeError, ValueError):
            limit = 10
        offset = max(0, request.args.get('offset', default=0, type=int))
        return jsonify(list_kg_versions(max(1, min(limit, 10)), offset=offset))

    @app.post('/api/kg/versions/compare')
    def fknow_compare_versions() -> Any:
        try:
            return jsonify(compare_kg_versions(request.get_json(silent=True)))
        except VersionHistoryConflict as exc:
            return jsonify(error=str(exc)), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.route('/api/kg/rollback', methods=['POST', 'OPTIONS'])
    def fknow_kg_rollback() -> Any:
        if request.method == 'OPTIONS':
            return ('', 204)

        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify(status='failed', error='无效的版本回退请求。'), 400
        version_ids = [payload.get(key) for key in ('targetVersionId', 'expectedLatestVersionId')]
        if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in version_ids):
            return jsonify(status='failed', error='无效的图谱版本编号。'), 400
        target_id, expected_latest_id = version_ids
        try:
            return jsonify(rollback_latest_kg_version(
                target_version_id=target_id,
                expected_latest_version_id=expected_latest_id,
            ))
        except VersionHistoryConflict as exc:
            return jsonify(status='failed', error=str(exc)), 409
        except Exception as exc:
            log.exception('version.rollback_failed')
            return jsonify({'status': 'failed', 'error': str(exc)}), 500

    @app.route('/api/kg/versions/save-as', methods=['POST', 'OPTIONS'])
    def fknow_kg_version_save_as() -> Any:
        if request.method == 'OPTIONS':
            return ('', 204)
        payload = request.get_json(silent=True) or {}
        try:
            return jsonify(save_kg_version_as_new_graph(
                payload.get('versionId'),
                payload.get('graphName'),
            ))
        except ValueError as exc:
            return jsonify({'status': 'failed', 'error': str(exc), 'message': str(exc)}), 400
        except Exception as exc:
            log.exception('version.save_as_failed')
            return jsonify({'status': 'failed', 'error': str(exc), 'message': str(exc)}), 500
