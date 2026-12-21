"""Stream stages and the normal JSON result over the same authenticated POST."""
from contextvars import copy_context
from functools import wraps
import json
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic

from flask import Response, current_app, g, request
from werkzeug.exceptions import HTTPException

from kg_tool.progress import stage_listener
from backend.system_log import finish_request, log


def _run_with_progress(view, args, kwargs, send=None):
    started = monotonic()
    last_update = 0.0

    def publish(event):
        nonlocal started, last_update
        now = monotonic()
        if 'stage' in event:
            if g.get('import_stage') == event['stage']:
                return
            previous = g.get('import_stage')
            g.import_stage = event['stage']
            log.info('import.stage', extra={'details': {
                'previous': previous, 'previous_ms': round((now - started) * 1000) if previous else None,
            }})
            started, last_update = now, 0.0
        else:
            if send is None or not g.get('import_stage'):
                return
            if event['completed'] < event['total'] and now - last_update < .2:
                return
            event['stage'] = g.import_stage
            last_update = now
        if send is not None:
            send(event)

    token = stage_listener.set(publish)
    try:
        return view(*args, **kwargs)
    finally:
        stage_listener.reset(token)


def stream_stages(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if request.method != "POST" or request.headers.get("Accept") != "application/x-ndjson":
            return _run_with_progress(view, args, kwargs)

        # Capture the selected graph and authenticated user before Flask pops
        # the request. The view receives only already-parsed data.
        context = copy_context()
        messages = SimpleQueue()

        def run():
            try:
                response = current_app.make_response(_run_with_progress(view, args, kwargs, messages.put))
            except HTTPException as exc:
                log.exception('import.http_failed')
                response = current_app.make_response(({"error": exc.description}, exc.code))
            except Exception:
                log.exception('import.unhandled')
                response = current_app.make_response(({"error": "处理失败，请查看服务日志。"}, 500))
            messages.put(response)
            finish_request(response.status_code)

        def generate():
            worker = Thread(target=context.run, args=(run,))
            worker.start()
            try:
                while True:
                    try:
                        item = messages.get(timeout=10)
                    except Empty:
                        # Keep the connection open during long model calls.
                        yield b"\n"
                        continue
                    if isinstance(item, dict):
                        yield json.dumps(item) + "\n"
                        continue
                    # Preserve the existing JSON, including large extraction results.
                    body = item.get_data().replace(b"\n", b"")
                    yield b'{"status":%d,"result":' % item.status_code + body + b"}\n"
                    break
            finally:
                # Let any in-flight graph write finish if the browser disconnects.
                worker.join()

        return Response(generate(), mimetype="application/x-ndjson",
                        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})

    return wrapped
