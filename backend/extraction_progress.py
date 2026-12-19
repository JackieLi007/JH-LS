"""Stream stages and the normal JSON result over the same authenticated POST."""
from contextvars import copy_context
from functools import wraps
import json
from queue import Empty, SimpleQueue
from threading import Thread

from flask import Response, current_app, request
from werkzeug.exceptions import HTTPException

from kg_tool.progress import stage_listener


def stream_stages(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if request.method != "POST" or request.headers.get("Accept") != "application/x-ndjson":
            return view(*args, **kwargs)

        # Capture the selected graph and authenticated user before Flask pops
        # the request. The view receives only already-parsed data.
        context = copy_context()
        messages = SimpleQueue()

        def run():
            stage_listener.set(messages.put)
            try:
                response = current_app.make_response(view(*args, **kwargs))
                messages.put(response)
            except HTTPException as exc:
                messages.put(current_app.make_response(({"error": exc.description}, exc.code)))
            except Exception:
                current_app.logger.exception("Extraction failed")
                messages.put(current_app.make_response(({"error": "处理失败，请查看服务日志。"}, 500)))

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
                    if isinstance(item, str):
                        yield json.dumps({"stage": item}) + "\n"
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
