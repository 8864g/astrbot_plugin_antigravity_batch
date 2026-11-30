import re
import secrets
import time
from pathlib import Path

from aiohttp import web

from .artifacts import MAX_REPORT_BYTES, validate_report
from .service import ReportService


UI_FILES = {"": "index.html", "app.js": "app.js", "app.css": "app.css"}
ID = re.compile(r"[a-f0-9]{16}")
WORKER_ID = re.compile(r"[a-f0-9]{32}")
RESULT_ERRORS = {
    "submit_failed": "反重力拒绝了任务提交。",
    "submit_unknown": "提交状态不明。已保留记录供核对。",
    "invalid_report": "反重力的报告文件未通过校验。",
    "timeout": "反重力未在期限内生成报告。",
}


def create_bridge(service: ReportService, worker_key: str, admin_key: str) -> web.Application:
    store = service.store

    @web.middleware
    async def protection(request: web.Request, handler):
        if request.path.startswith("/worker/"):
            key = worker_key
        elif request.path.startswith("/admin/"):
            key = admin_key
        else:
            key = None
        if key is not None:
            supplied = request.headers.get("Authorization", "")
            if not key or not secrets.compare_digest(supplied.encode(), f"Bearer {key}".encode()):
                raise web.HTTPUnauthorized()
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    async def static(request: web.Request) -> web.StreamResponse:
        name = UI_FILES.get(request.match_info.get("file", ""))
        if not name:
            raise web.HTTPNotFound()
        path = Path(__file__).with_name("ui") / name
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
            "Referrer-Policy": "no-referrer",
        })

    def worker(request: web.Request) -> str:
        ident = request.headers.get("X-Worker-ID", "")
        if not WORKER_ID.fullmatch(ident):
            raise web.HTTPBadRequest(text="无效的工作器标识。")
        return ident

    async def claim(request: web.Request) -> web.Response:
        ident = worker(request)
        now = int(time.time())
        service.worker_seen = now
        store.expire(now, service.timeout)
        active = store.next_state("running") or store.next_state("queued")
        if active:
            settings = service.groups.get(active["group_id"])
            if not settings or settings.platform != active["platform"]:
                store.mark(active["id"], active["state"], "failed", "该群或平台已从配置中移除。")
                return web.json_response({"job": None, "timeout": service.timeout})
        job = store.claim(ident, now)
        return web.json_response({"job": job, "timeout": service.timeout})

    async def result(request: web.Request) -> web.Response:
        ident = request.match_info["job"]
        owner = worker(request)
        row = store.get(ident) if ID.fullmatch(ident) else None
        if row is None or row["worker"] != owner:
            raise web.HTTPNotFound()
        if row["state"] != "running":
            if row["state"] in ("ready", "sending", "sent", "failed", "timeout", "uncertain"):
                return web.json_response({"state": row["state"]})
            raise web.HTTPConflict()
        reason = request.headers.get("X-Report-Error", "")
        if reason:
            if reason not in RESULT_ERRORS:
                raise web.HTTPBadRequest()
            state = "uncertain" if reason == "submit_unknown" else "timeout" if reason == "timeout" else "failed"
            store.mark(ident, "running", state, RESULT_ERRORS[reason])
            return web.json_response({"state": state})
        ext = request.headers.get("X-Report-Extension", "")
        data = await request.read()
        try:
            validate_report(ext, data)
        except (UnicodeError, ValueError) as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        # Either the file and transition belong to the current job, or the server rejects the late result.
        latest = store.get(ident)
        if latest["state"] != "running":
            return web.json_response({"state": latest["state"]})
        filename = ident + ext
        target = service.archive / filename
        pending = target.with_suffix(ext + ".part")
        pending.write_bytes(data)
        pending.replace(target)
        store.mark(ident, "running", "ready", filename=filename)
        return web.json_response({"state": "ready"})

    async def status(request: web.Request) -> web.Response:
        groups = [
            {"id": group.group_id, "platform": group.platform, "period": group.period // 60,
             "max_items": group.max_items, "pending": store.pending(group.group_id)}
            for group in service.groups.values()
        ]
        return web.json_response({
            "paused": store.paused(), "groups": groups, "jobs": store.recent(),
            "worker_online": int(time.time()) - service.worker_seen < 25,
        })

    async def set_pause(request: web.Request) -> web.Response:
        data = await request.json()
        if not isinstance(data.get("paused"), bool):
            raise web.HTTPBadRequest()
        store.set_pause(data["paused"])
        return web.json_response({"paused": store.paused()})

    async def history(request: web.Request) -> web.Response:
        data = await request.json()
        try:
            group = int(data["group"])
            if group not in service.groups:
                raise web.HTTPForbidden(text="群尚未在插件中启用。")
            ident, inserted = await service.enqueue_history(group, data["start"], data["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise web.HTTPBadRequest(text="请填写有效的时间区间。") from exc
        except RuntimeError as exc:
            raise web.HTTPBadGateway(text=str(exc)) from None
        return web.json_response({"id": ident, "inserted": inserted})

    def report_job(request: web.Request):
        ident = request.match_info["job"]
        row = store.get(ident) if ID.fullmatch(ident) else None
        if not row or not row["filename"] or not re.fullmatch(rf"{ident}\.(?:docx|txt|zip)", row["filename"]):
            raise web.HTTPNotFound()
        return row

    async def download(request: web.Request) -> web.StreamResponse:
        row = report_job(request)
        path = service.archive / row["filename"]
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{path.name}"'})

    async def confirm(request: web.Request) -> web.Response:
        row = report_job(request)
        try:
            found = await service.confirm_delivery(row)
        except Exception:
            raise web.HTTPBadGateway(text="暂时无法向 QQ 查询群文件。") from None
        return web.json_response({"found": found})

    app = web.Application(client_max_size=MAX_REPORT_BYTES + 1, middlewares=[protection])
    app.router.add_get("/", static)
    app.router.add_get("/{file:app\\.js|app\\.css}", static)
    app.router.add_post("/worker/claim", claim)
    app.router.add_post("/worker/jobs/{job}", result)
    app.router.add_get("/admin/status", status)
    app.router.add_post("/admin/pause", set_pause)
    app.router.add_post("/admin/history", history)
    app.router.add_get("/admin/jobs/{job}/download", download)
    app.router.add_post("/admin/jobs/{job}/confirm", confirm)
    return app
