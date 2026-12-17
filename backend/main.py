"""FastAPI server for Verilog Studio AI IDE."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import Cookie, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.agent import run_agent_stream
from backend.auth import (
    SESSION_COOKIE,
    SESSION_TTL_SECONDS,
    authenticate_user,
    create_session_token,
    invalidate_session_token,
    register_user,
    verify_session_token,
)
from backend.storage import cache_get, cache_set, storage_status
from backend.verilog_engine import (
    detect_top_modules,
    elaborate_project,
    has_iverilog,
    lint_project,
    parse_project,
    simulate_project,
)
from backend.workspace_manager import STARTER_TEMPLATES, WorkspaceManager

load_dotenv()

app = FastAPI(title="Verilog Copilot", version="1.0.0")
_anon_ws = WorkspaceManager()

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@app.middleware("http")
async def add_cache_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/") and "v=" in str(request.url.query):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


def _get_ws(vp_session: str | None) -> WorkspaceManager:
    user = verify_session_token(vp_session)
    if user and user.get("email"):
        return WorkspaceManager(user_email=user["email"])
    return _anon_ws


def _get_verilog_files(target_ws: WorkspaceManager) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in target_ws.list_files():
        if rel.endswith((".v", ".sv")):
            out[rel] = target_ws.read_file(rel)
    return out


def _project_hash(files: dict[str, str], extra: str = "") -> str:
    h = hashlib.sha256()
    for k in sorted(files.keys()):
        h.update(k.encode("utf-8"))
        h.update(files[k].encode("utf-8"))
    h.update(extra.encode("utf-8"))
    return h.hexdigest()[:24]


class FileWriteReq(BaseModel):
    path: str
    content: str


class FolderReq(BaseModel):
    path: str


class TemplateReq(BaseModel):
    name: str


class SimReq(BaseModel):
    top_module: str | None = None
    max_time: int = 2000


class ElabReq(BaseModel):
    top_module: str | None = None


class RenameReq(BaseModel):
    old_path: str
    new_path: str


class DuplicateReq(BaseModel):
    path: str


class LintReq(BaseModel):
    unsaved: dict[str, str] = {}


class RegisterReq(BaseModel):
    email: str
    password: str
    name: str = ""


class LoginReq(BaseModel):
    email: str
    password: str


class AgentReq(BaseModel):
    prompt: str
    model: str = "gemini-3.5-flash-lite"
    history: list[dict[str, str]] = []
    active_file: str | None = None
    active_content: str | None = None


def _get_verilog_files() -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in ws.list_files():
        if rel.endswith((".v", ".sv")):
            out[rel] = ws.read_file(rel)
    return out


@app.get("/api/auth/me")
def auth_me(vp_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    user = verify_session_token(vp_session)
    return {"authenticated": user is not None, "user": user}


@app.post("/api/auth/register")
def auth_register(req: RegisterReq) -> JSONResponse:
    try:
        user = register_user(req.email, req.password, req.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    token = create_session_token(user["email"], user["name"])
    resp = JSONResponse({"authenticated": True, "user": user})
    resp.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )
    return resp


@app.post("/api/auth/login")
def auth_login(req: LoginReq) -> JSONResponse:
    try:
        user = authenticate_user(req.email, req.password)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    token = create_session_token(user["email"], user["name"])
    resp = JSONResponse({"authenticated": True, "user": user})
    resp.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )
    return resp


@app.post("/api/auth/logout")
def auth_logout(vp_session: str | None = Cookie(default=None)) -> JSONResponse:
    invalidate_session_token(vp_session)
    resp = JSONResponse({"authenticated": False, "user": None})
    resp.delete_cookie(key=SESSION_COOKIE, path="/")
    return resp


@app.get("/api/status")
def get_status() -> dict[str, Any]:
    return {
        "has_env_api_key": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
        "has_iverilog": has_iverilog(),
        "templates": list(STARTER_TEMPLATES.keys()),
        "storage": storage_status(),
    }


@app.get("/api/workspace/tree")
def get_tree(vp_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    cur_ws = _get_ws(vp_session)
    files = _get_verilog_files(cur_ws)
    modules_map, errors = parse_project(files)
    info = detect_top_modules(modules_map)
    return {
        "tree": cur_ws.list_tree(),
        "modules_info": info,
        "parse_errors": errors,
    }


@app.get("/api/workspace/file")
def read_file(path: str = Query(...), vp_session: str | None = Cookie(default=None)) -> dict[str, str]:
    cur_ws = _get_ws(vp_session)
    try:
        return {"path": path, "content": cur_ws.read_file(path)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/file")
def write_file(req: FileWriteReq, vp_session: str | None = Cookie(default=None)) -> dict[str, str]:
    cur_ws = _get_ws(vp_session)
    try:
        saved = cur_ws.write_file(req.path, req.content)
        return {"path": saved, "status": "saved"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/folder")
def create_folder(req: FolderReq, vp_session: str | None = Cookie(default=None)) -> dict[str, str]:
    cur_ws = _get_ws(vp_session)
    try:
        created = cur_ws.create_folder(req.path)
        return {"path": created, "status": "created"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/workspace/path")
def delete_path(path: str = Query(...), vp_session: str | None = Cookie(default=None)) -> dict[str, str]:
    cur_ws = _get_ws(vp_session)
    try:
        cur_ws.delete_path(path)
        return {"path": path, "status": "deleted"}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/template")
def load_template(req: TemplateReq, vp_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    cur_ws = _get_ws(vp_session)
    try:
        files = cur_ws.load_template(req.name)
        return {"template": req.name, "files": files}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/rename")
def rename_path(req: RenameReq, vp_session: str | None = Cookie(default=None)) -> dict[str, str]:
    cur_ws = _get_ws(vp_session)
    try:
        new_p = cur_ws.rename_path(req.old_path, req.new_path)
        return {"old_path": req.old_path, "new_path": new_p, "status": "renamed"}
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/duplicate")
def duplicate_path(req: DuplicateReq, vp_session: str | None = Cookie(default=None)) -> dict[str, str]:
    cur_ws = _get_ws(vp_session)
    try:
        new_p = cur_ws.duplicate_path(req.path)
        return {"path": new_p, "status": "duplicated"}
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/workspace/export-zip")
def export_zip(vp_session: str | None = Cookie(default=None)) -> Response:
    cur_ws = _get_ws(vp_session)
    data = cur_ws.export_zip_bytes()
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=verilog_project.zip"},
    )


@app.post("/api/lint")
def run_lint(req: LintReq, vp_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    cur_ws = _get_ws(vp_session)
    files = _get_verilog_files(cur_ws)
    for p, content in req.unsaved.items():
        if p.endswith((".v", ".sv")):
            files[p] = content
    return lint_project(files)


@app.post("/api/simulate")
def run_sim(req: SimReq, vp_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    cur_ws = _get_ws(vp_session)
    files = _get_verilog_files(cur_ws)
    key = f"vp:sim:{_project_hash(files, f'{req.top_module}:{req.max_time}')}"
    cached = cache_get(key)
    if isinstance(cached, dict):
        cached["cached"] = True
        return cached
    res = simulate_project(files, top_module=req.top_module, max_time=req.max_time)
    if res.get("success"):
        cache_set(key, res, ttl_seconds=600)
    return res


@app.post("/api/elaborate")
def run_elab(req: ElabReq, vp_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    cur_ws = _get_ws(vp_session)
    files = _get_verilog_files(cur_ws)
    key = f"vp:elab:{_project_hash(files, str(req.top_module))}"
    cached = cache_get(key)
    if isinstance(cached, dict):
        cached["cached"] = True
        return cached
    res = elaborate_project(files, top_module=req.top_module)
    if res.get("success"):
        cache_set(key, res, ttl_seconds=600)
    return res


@app.post("/api/agent/stream")
def agent_stream(req: AgentReq, vp_session: str | None = Cookie(default=None)) -> StreamingResponse:
    cur_ws = _get_ws(vp_session)
    def event_gen():
        for evt in run_agent_stream(
            prompt=req.prompt,
            ws=cur_ws,
            model=req.model,
            history=req.history,
            active_file=req.active_file,
            active_content=req.active_content,
        ):
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(event_gen(), media_type="text/event-stream")


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(
        str(FRONTEND_DIR / "index.html"),
        headers={"Cache-Control": "no-store, max-age=0"},
    )
