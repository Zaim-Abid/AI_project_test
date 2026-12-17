"""FastAPI server for Verilog Studio AI IDE."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import Cookie, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.agent import run_agent_stream
from backend.auth import (
    SESSION_COOKIE,
    SESSION_TTL_SECONDS,
    authenticate_user,
    create_session_token,
    register_user,
    verify_session_token,
)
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

app = FastAPI(title="VerilogPilot IDE", version="1.0.0")
ws = WorkspaceManager()

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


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
    model: str = "gemini-3.8-flash"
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
def auth_logout() -> JSONResponse:
    resp = JSONResponse({"authenticated": False, "user": None})
    resp.delete_cookie(key=SESSION_COOKIE, path="/")
    return resp


@app.get("/api/status")
def get_status() -> dict[str, Any]:
    return {
        "has_env_api_key": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
        "has_iverilog": has_iverilog(),
        "templates": list(STARTER_TEMPLATES.keys()),
    }


@app.get("/api/workspace/tree")
def get_tree() -> dict[str, Any]:
    files = _get_verilog_files()
    modules_map, errors = parse_project(files)
    info = detect_top_modules(modules_map)
    return {
        "tree": ws.list_tree(),
        "modules_info": info,
        "parse_errors": errors,
    }


@app.get("/api/workspace/file")
def read_file(path: str = Query(...)) -> dict[str, str]:
    try:
        return {"path": path, "content": ws.read_file(path)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/file")
def write_file(req: FileWriteReq) -> dict[str, str]:
    try:
        saved = ws.write_file(req.path, req.content)
        return {"path": saved, "status": "saved"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/folder")
def create_folder(req: FolderReq) -> dict[str, str]:
    try:
        created = ws.create_folder(req.path)
        return {"path": created, "status": "created"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/workspace/path")
def delete_path(path: str = Query(...)) -> dict[str, str]:
    try:
        ws.delete_path(path)
        return {"path": path, "status": "deleted"}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/template")
def load_template(req: TemplateReq) -> dict[str, Any]:
    try:
        files = ws.load_template(req.name)
        return {"template": req.name, "files": files}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/rename")
def rename_path(req: RenameReq) -> dict[str, str]:
    try:
        new_p = ws.rename_path(req.old_path, req.new_path)
        return {"old_path": req.old_path, "new_path": new_p, "status": "renamed"}
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workspace/duplicate")
def duplicate_path(req: DuplicateReq) -> dict[str, str]:
    try:
        new_p = ws.duplicate_path(req.path)
        return {"path": new_p, "status": "duplicated"}
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/workspace/export-zip")
def export_zip() -> Response:
    data = ws.export_zip_bytes()
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=verilog_project.zip"},
    )


@app.post("/api/lint")
def run_lint(req: LintReq) -> dict[str, Any]:
    files = _get_verilog_files()
    for p, content in req.unsaved.items():
        if p.endswith((".v", ".sv")):
            files[p] = content
    return lint_project(files)


@app.post("/api/simulate")
def run_sim(req: SimReq) -> dict[str, Any]:
    files = _get_verilog_files()
    return simulate_project(files, top_module=req.top_module, max_time=req.max_time)


@app.post("/api/elaborate")
def run_elab(req: ElabReq) -> dict[str, Any]:
    files = _get_verilog_files()
    return elaborate_project(files, top_module=req.top_module)


@app.post("/api/agent/stream")
def agent_stream(req: AgentReq) -> StreamingResponse:
    def event_gen():
        for evt in run_agent_stream(
            prompt=req.prompt,
            ws=ws,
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
