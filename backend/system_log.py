"""Bounded JSON logs for the web app and its graph processing workers."""
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import time
import traceback
from uuid import uuid4

from flask import g, has_request_context, request


log = logging.getLogger('jh')
DEFAULT_LOG_DIR = Path(__file__).resolve().parents[1] / 'logs'


class EventFormatter(logging.Formatter):
    def format(self, record):
        data = {
            'time': datetime.fromtimestamp(record.created, timezone.utc).astimezone().isoformat(timespec='milliseconds'),
            'level': record.levelname, 'event': record.getMessage(),
        }
        if has_request_context():
            data.update(request_id=g.get('request_id'), method=request.method,
                        route=request.url_rule.rule if request.url_rule else '(unmatched)',
                        graph=g.get('knowledge_graph_database'), import_id=g.get('import_id'),
                        stage=g.get('import_stage'))
        data.update(getattr(record, 'details', {}))
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            # Driver/LLM errors can contain credentials, rows or entire prompts.
            # Capture exception types and frame locations without bodies or locals.
            data['exception'] = type(exc).__name__
            data['traceback'] = [
                f'{Path(frame.filename).name}:{frame.lineno} in {frame.name}'
                for frame in traceback.extract_tb(record.exc_info[2])
            ]
            if exc.__cause__:
                data['cause'] = type(exc.__cause__).__name__
            if isinstance(exc, OSError):
                data['errno'] = exc.errno
        return json.dumps({k: v for k, v in data.items() if v is not None}, ensure_ascii=False)


def configure_logging():
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    log.propagate = False
    directory = Path(os.environ.get('JH_LOG_DIR') or DEFAULT_LOG_DIR)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(directory / 'system.log', maxBytes=5 * 1024 * 1024,
                                      backupCount=5, encoding='utf-8')
    except OSError:
        handler = logging.StreamHandler()
        handler.setFormatter(EventFormatter())
        log.addHandler(handler)
        log.exception('log.file_unavailable')
        return
    handler.setFormatter(EventFormatter())
    log.addHandler(handler)


def finish_request(status):
    if 'request_started' not in g:
        return
    elapsed = round((time.monotonic() - g.request_started) * 1000)
    level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
    log.log(level, 'request.finished', extra={'details': {'status': status, 'elapsed_ms': elapsed}})


def install_request_logging(app):
    configure_logging()

    @app.before_request
    def begin_request():
        if not request.path.startswith('/api/') or request.method == 'OPTIONS':
            return
        g.request_started = time.monotonic()
        g.request_id = uuid4().hex[:16]
        batch = request.headers.get('X-Import-ID', '')
        if re.fullmatch(r'[a-fA-F0-9-]{32,36}', batch):
            g.import_id = batch
        log.info('request.started')

    @app.after_request
    def end_request(response):
        if 'request_id' in g:
            response.headers['X-Request-ID'] = g.request_id
            # A streamed 200 only confirms headers. The worker knows the real result.
            if response.mimetype != 'application/x-ndjson':
                finish_request(response.status_code)
        return response

    @app.teardown_request
    def report_unhandled(error):
        if error is not None:
            log.error('request.unhandled', exc_info=error)
