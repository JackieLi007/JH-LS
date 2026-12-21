import io
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask, g

from backend import fknow_routes
from backend.system_log import EventFormatter, configure_logging, install_request_logging, log
from kg_tool.progress import report_stage, stage_listener, tracked


class SystemLogTest(unittest.TestCase):
    def test_log_rotates_and_is_configured_once(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, JH_LOG_DIR=directory), \
                patch.object(log, 'handlers', []), patch.object(log, 'propagate', False), \
                patch.object(log, 'level', logging.INFO):
            configure_logging()
            configure_logging()
            handler, = log.handlers
            try:
                self.assertEqual(handler.maxBytes, 5 * 1024 * 1024)
                self.assertEqual(handler.backupCount, 5)
                handler.maxBytes = 120
                for index in range(9):
                    log.info('import.stage', extra={'details': {'index': index}})
                files = list(Path(directory).glob('system.log*'))
                self.assertEqual(len(files), 6)
                self.assertEqual(json.loads((Path(directory) / 'system.log').read_text(encoding='utf8'))['index'], 8)
            finally:
                handler.close()


class ImportProgressTest(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        handler = logging.StreamHandler(self.output)
        handler.setFormatter(EventFormatter())
        self.enterContext(patch.object(log, 'handlers', [handler]))
        self.enterContext(patch.object(log, 'level', logging.INFO))
        self.enterContext(patch.object(fknow_routes, 'kg_auto_build_enabled', return_value=False))
        app = Flask(__name__)
        install_request_logging(app)
        fknow_routes.register_fknow_routes(app)

        @app.before_request
        def select_graph():
            g.knowledge_graph_database = 'test-graph'

        self.client = app.test_client()

    def upload(self, streamed=True):
        headers = {'X-Import-ID': 'b' * 32, 'Authorization': 'Bearer private-token'}
        if streamed:
            headers['Accept'] = 'application/x-ndjson'
        return self.client.post('/api/extract?token=private-query', headers=headers, data={
            'file': (io.BytesIO(b'private-content'), 'private-file.docx'), 'sourceType': 'document',
        })

    def records(self, response):
        raw = self.output.getvalue()
        self.assertNotIn('private-', raw)
        events = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual({e['request_id'] for e in events}, {response.headers['X-Request-ID']})
        self.assertEqual({e['import_id'] for e in events}, {'b' * 32})
        self.assertEqual(events[0]['event'], 'request.started')
        self.assertEqual(events[-1]['event'], 'request.finished')
        self.assertGreaterEqual(events[-1]['elapsed_ms'], 0)
        self.assertIsNone(stage_listener.get())
        return events

    def test_throttle_retains_counts_and_resets_between_stages(self):
        def extract(*args):
            for _ in tracked(range(20000), '行'):
                continue
            report_stage('prepare')
            list(tracked(range(2), '个节点'))
            return {'ok': True}

        with patch.object(fknow_routes, 'get_document_extraction_result', side_effect=extract), \
                patch('backend.extraction_progress.monotonic', return_value=12):
            response = self.upload()
            messages = [json.loads(line) for line in response.data.splitlines()]
        self.assertEqual(messages[-1]['status'], 200)
        self.assertEqual([(m['stage'], m.get('completed')) for m in messages[:-1]], [
            ('document', None), ('document', 0), ('document', 20000),
            ('prepare', None), ('prepare', 0), ('prepare', 2),
        ])
        self.assertEqual(messages[2]['unit'], '行')
        self.assertEqual(messages[2]['total'], 20000)
        events = self.records(response)
        self.assertEqual([e['stage'] for e in events if e['event'] == 'import.stage'], ['document', 'prepare'])
        self.assertEqual(events[-1]['status'], 200)

    def test_stream_logs_real_error_status_and_safe_traceback(self):
        with patch.object(fknow_routes, 'get_document_extraction_result', side_effect=ValueError('private-error')):
            response = self.upload()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(json.loads(response.data.splitlines()[-1])['status'], 400)
        events = self.records(response)
        self.assertEqual(events[-1]['status'], 400)
        error, = [e for e in events if e['level'] == 'ERROR']
        self.assertEqual(error['exception'], 'ValueError')
        self.assertEqual(error['graph'], 'test-graph')
        self.assertEqual(error['stage'], 'document')
        self.assertTrue(any('extract_uploaded' in frame for frame in error['traceback']))

    def test_plain_json_keeps_its_contract_and_logs_stages(self):
        with patch.object(fknow_routes, 'get_document_extraction_result', return_value={'ok': True}):
            response = self.upload(streamed=False)
        self.assertEqual(response.json, {'ok': True, 'linkKnowledge': True})
        events = self.records(response)
        self.assertEqual(events[-1]['stage'], 'document')
        self.assertEqual(events[-1]['status'], 200)
