from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .zabbix_sync import Connection, SyncEngine, ZabbixClient

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("sync_manager")

app = FastAPI(title="Zabbix Sync Manager", version="0.1.6")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

SETTINGS_PATH = Path(os.getenv("SETTINGS_PATH", "/data/connections.json"))

DEFAULT_CONFIG = {
    "source": {
        "name": "Zabbix 1",
        "url": "http://zbx1-web:8080/api_jsonrpc.php",
        "username": "Admin",
        "password": "zabbix",
        "token": "",
        "verify_ssl": False,
    },
    "target": {
        "name": "Zabbix 2",
        "url": "http://zbx2-web:8080/api_jsonrpc.php",
        "username": "Admin",
        "password": "zabbix",
        "token": "",
        "verify_ssl": False,
    },
}


class ConnectionModel(BaseModel):
    name: str
    url: str
    username: str = ""
    password: str = ""
    token: str = ""
    verify_ssl: bool = True


class ConfigModel(BaseModel):
    source: ConnectionModel
    target: ConnectionModel


class SelectionModel(BaseModel):
    selections: dict[str, list[str]] = Field(default_factory=dict)
    auto_dependencies: bool = True
    temporary_password: str = ""


def _migrate_config(cfg: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    changed = False
    replacements = {
        "http://zbx1-web/api_jsonrpc.php": "http://zbx1-web:8080/api_jsonrpc.php",
        "http://zbx2-web/api_jsonrpc.php": "http://zbx2-web:8080/api_jsonrpc.php",
    }
    for side in ("source", "target"):
        conn = cfg.get(side)
        if not isinstance(conn, dict):
            continue
        url = conn.get("url")
        if url in replacements:
            conn["url"] = replacements[url]
            changed = True
    return cfg, changed


def load_config() -> dict[str, Any]:
    if SETTINGS_PATH.exists():
        try:
            cfg = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            cfg, changed = _migrate_config(cfg)
            if changed:
                SETTINGS_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            return cfg
        except Exception:
            logger.exception("Falha ao carregar %s; usando configuração padrão", SETTINGS_PATH)
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    SETTINGS_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def make_client(side: str) -> ZabbixClient:
    cfg = load_config()[side]
    return ZabbixClient(Connection(**cfg))


def engine() -> SyncEngine:
    return SyncEngine(make_client("source"), make_client("target"))


# Jobs are intentionally in-memory: they are short-lived preview/sync operations and
# the portal runs as a single uvicorn process. This lets the frontend poll debug logs
# while the API operation is still running without persisting secrets or payloads.
_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_job_log(job_id: str, level: str, message: str) -> None:
    entry: dict[str, Any]
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return
        seq = int(job.get("next_seq", 1))
        job["next_seq"] = seq + 1
        entry = {
            "seq": seq,
            "timestamp": _utc_now(),
            "level": level,
            "message": message,
        }
        job["logs"].append(entry)
        # Cap memory use for very large syncs while retaining enough debug history.
        if len(job["logs"]) > 5000:
            job["logs"] = job["logs"][-5000:]
        job["updated_at"] = entry["timestamp"]
    getattr(logger, "warning" if level == "warning" else "error" if level == "error" else "info")(
        "job=%s %s", job_id, message
    )


def _run_job(job_id: str, kind: str, body: SelectionModel) -> None:
    with _jobs_lock:
        _jobs[job_id]["status"] = "running"
        _jobs[job_id]["updated_at"] = _utc_now()

    def emit(level: str, message: str) -> None:
        _append_job_log(job_id, level, message)

    try:
        emit("info", f"Job {kind} iniciado.")
        sync_engine = engine()
        if kind == "preview":
            result = sync_engine.preview(
                body.selections, body.auto_dependencies, body.temporary_password, log=emit
            )
        elif kind == "sync":
            result = sync_engine.sync(
                body.selections, body.auto_dependencies, body.temporary_password, log=emit
            )
        else:
            raise ValueError(f"Tipo de job desconhecido: {kind}")
        emit("success", f"Job {kind} finalizado.")
        with _jobs_lock:
            _jobs[job_id]["result"] = result
            _jobs[job_id]["status"] = "completed"
            _jobs[job_id]["updated_at"] = _utc_now()
    except Exception as exc:
        logger.exception("Job %s (%s) falhou", job_id, kind)
        emit("error", f"Job {kind} falhou: {exc}")
        with _jobs_lock:
            _jobs[job_id]["error"] = str(exc)
            _jobs[job_id]["status"] = "failed"
            _jobs[job_id]["updated_at"] = _utc_now()


def _start_job(kind: str, body: SelectionModel) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    now = _utc_now()
    with _jobs_lock:
        _jobs[job_id] = {
            "job_id": job_id,
            "kind": kind,
            "status": "queued",
            "created_at": now,
            "updated_at": now,
            "logs": [],
            "next_seq": 1,
            "result": None,
            "error": None,
        }
    thread = threading.Thread(target=_run_job, args=(job_id, kind, body), daemon=True)
    thread.start()
    return {"job_id": job_id, "status": "queued", "kind": kind}


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "zabbix-sync-manager", "version": "0.1.6"}


@app.get("/api/config", response_model=ConfigModel)
def get_config() -> dict[str, Any]:
    return load_config()


@app.put("/api/config", response_model=ConfigModel)
def put_config(config: ConfigModel) -> dict[str, Any]:
    data = config.model_dump()
    save_config(data)
    return data


@app.post("/api/test-connections")
def test_connections() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for side in ("source", "target"):
        try:
            cli = make_client(side)
            version = cli.version()
            cli.login()
            out[side] = {"ok": True, "version": version}
        except Exception as exc:
            logger.exception("Falha no teste de conexão do lado %s", side)
            out[side] = {"ok": False, "error": str(exc)}
    return out


@app.get("/api/inventory")
def inventory() -> dict[str, Any]:
    try:
        src, dst = engine().snapshots()
        rows = src.inventory_rows(dst)
        counts = {
            c: {
                "total": len(items),
                "missing": sum(1 for i in items if i["status"] == "missing"),
                "different": sum(1 for i in items if i["status"] == "different"),
                "equal": sum(1 for i in items if i["status"] == "equal"),
            }
            for c, items in rows.items()
        }
        return {
            "versions": {"source": src.version, "target": dst.version},
            "categories": rows,
            "counts": counts,
            "limitations": [
                "Senhas de usuários não podem ser lidas do Zabbix 1. Usuários novos exigem senha temporária; existentes preservam a senha do destino.",
                "Segredos de media types e scripts podem não ser retornados pela API e não são sobrescritos quando vierem vazios/mascarados.",
                "O sync não remove objetos extras do Zabbix 2; cria ou atualiza apenas o que foi selecionado do Zabbix 1.",
                "Permissões de grupos e actions que apontam para hosts, host groups, templates ou triggers exigem que esses objetos já existam no Zabbix 2 com o mesmo nome/chave lógica.",
                "Roles remapeiam módulos de frontend pelo ID estável do módulo, nunca pelo moduleid local do banco.",
            ],
        }
    except Exception as exc:
        logger.exception("Falha ao carregar inventário")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# Synchronous endpoints kept for compatibility/automation.
@app.post("/api/preview")
def preview(body: SelectionModel) -> dict[str, Any]:
    try:
        return engine().preview(body.selections, body.auto_dependencies, body.temporary_password)
    except Exception as exc:
        logger.exception("Falha no preview síncrono")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/sync")
def sync(body: SelectionModel) -> dict[str, Any]:
    try:
        return engine().sync(body.selections, body.auto_dependencies, body.temporary_password)
    except Exception as exc:
        logger.exception("Falha no sync síncrono")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/jobs/preview")
def start_preview_job(body: SelectionModel) -> dict[str, Any]:
    return _start_job("preview", body)


@app.post("/api/jobs/sync")
def start_sync_job(body: SelectionModel) -> dict[str, Any]:
    return _start_job("sync", body)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job não encontrado ou expirado.")
        # JSON round-trip gives the caller a detached snapshot while the worker may append logs.
        return json.loads(json.dumps(job))
