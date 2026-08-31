from __future__ import annotations

import json
import math
import os
import threading
import time
import traceback
import uuid
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from .comparison import ComparisonEngine
from .models import ComparisonFrontModel, ConnectionsModel
from .zabbix_client import Connection, ZabbixClient

VERSION = "0.1.2"
SETTINGS_PATH = Path(os.getenv("SETTINGS_PATH", "/data/settings.json"))
CACHE_TTL = int(os.getenv("CACHE_TTL_SECONDS", "300"))
BATCH_SIZE = max(1, int(os.getenv("ZABBIX_BATCH_SIZE", "100")))
API_TIMEOUT = float(os.getenv("ZABBIX_API_TIMEOUT_SECONDS", "180"))
MAX_CACHE_ENTRIES = max(1, int(os.getenv("MAX_SECTION_CACHE_ENTRIES", "4")))
LOG_LIMIT = max(100, int(os.getenv("CONSOLE_LOG_LIMIT", "3000")))

DEFAULT_SETTINGS: dict[str, Any] = {
    "connections": {
        "source": {
            "name": "Zabbix 1",
            "url": "http://compare-zbx1-web:8080/api_jsonrpc.php",
            "username": "Admin",
            "password": "zabbix",
            "token": "",
            "verify_ssl": False,
        },
        "target": {
            "name": "Zabbix 2",
            "url": "http://compare-zbx2-web:8080/api_jsonrpc.php",
            "username": "Admin",
            "password": "zabbix",
            "token": "",
            "verify_ssl": False,
        },
    },
    "fronts": [
        {
            "id": "lab-network",
            "name": "LAB / Network",
            "source_groups": ["LAB/Network"],
            "target_groups": ["LAB/Network"],
            "source_enabled_hosts_only": True,
            "event_window_hours": 24,
            "event_clock_tolerance_seconds": 10,
            "max_events_per_side": 5000,
            "data_clock_tolerance_seconds": 120,
            "data_stale_after_minutes": 30,
            "numeric_value_tolerance": 0.0,
        }
    ],
}

app = FastAPI(title="Zabbix Environment Compare", version=VERSION)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

_lock = threading.RLock()
# Cache stores already-normalized section responses.  This avoids retaining both
# huge raw snapshots and response rows in memory.  LRU eviction bounds memory.
_section_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_console: deque[dict[str, Any]] = deque(maxlen=LOG_LIMIT)
_log_seq = 0
_jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
_jobs_by_key: dict[str, str] = {}
MAX_JOB_HISTORY = 50


def append_log(message: str, level: str = "INFO", context: str = "") -> None:
    global _log_seq
    with _lock:
        _log_seq += 1
        entry = {
            "seq": _log_seq,
            "ts": time.time(),
            "level": level,
            "context": context,
            "message": str(message),
        }
        _console.append(entry)
    # Keep Docker logs useful too. No token/password is ever included here.
    print(f"[{level}] {context + ' | ' if context else ''}{message}", flush=True)


def load_settings() -> dict[str, Any]:
    with _lock:
        if SETTINGS_PATH.exists():
            try:
                data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                data.setdefault("connections", DEFAULT_SETTINGS["connections"])
                data.setdefault("fronts", [])
                return data
            except Exception as exc:
                append_log(f"Falha ao ler settings.json; usando defaults: {exc}", "WARN", "settings")
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(json.dumps(DEFAULT_SETTINGS))
        SETTINGS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return data


def clear_section_cache() -> None:
    with _lock:
        _section_cache.clear()


def save_settings(data: dict[str, Any]) -> None:
    with _lock:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        _section_cache.clear()


def make_client(side: str) -> ZabbixClient:
    cfg = load_settings()["connections"][side]
    return ZabbixClient(Connection(**cfg), timeout=API_TIMEOUT, log=lambda msg: append_log(msg, "INFO", side))


def make_engine() -> ComparisonEngine:
    return ComparisonEngine(make_client("source"), make_client("target"))


def get_front(front_id: str) -> ComparisonFrontModel:
    for raw in load_settings().get("fronts", []):
        if raw.get("id") == front_id:
            return ComparisonFrontModel(**raw)
    raise HTTPException(status_code=404, detail="Frente de comparação não encontrada")


def cache_key(front: ComparisonFrontModel, section: str) -> str:
    return f"{front.id}:{section}"


def get_cached(front: ComparisonFrontModel, section: str) -> dict[str, Any] | None:
    key = cache_key(front, section)
    with _lock:
        cached = _section_cache.get(key)
        if not cached:
            return None
        if time.time() - cached[0] > CACHE_TTL:
            _section_cache.pop(key, None)
            return None
        _section_cache.move_to_end(key)
        return cached[1]


def put_cached(front: ComparisonFrontModel, section: str, result: dict[str, Any]) -> None:
    key = cache_key(front, section)
    with _lock:
        _section_cache[key] = (time.time(), result)
        _section_cache.move_to_end(key)
        while len(_section_cache) > MAX_CACHE_ENTRIES:
            evicted_key, _ = _section_cache.popitem(last=False)
            append_log(f"Cache LRU removeu {evicted_key}", "INFO", "cache")


def section_result(front: ComparisonFrontModel, section: str, refresh: bool = False) -> dict[str, Any]:
    if not refresh:
        cached = get_cached(front, section)
        if cached is not None:
            append_log(f"Cache hit: {front.name} / {section}", "INFO", "cache")
            return cached

    trace_id = uuid.uuid4().hex[:8]
    context = f"{front.name}/{section}/{trace_id}"
    append_log(
        f"Início da coleta; batch={BATCH_SIZE}, api_timeout={API_TIMEOUT:.0f}s, grupos Z1={len(front.source_groups)}, Z2={len(front.target_groups)}",
        "INFO",
        context,
    )
    started = time.monotonic()
    try:
        engine = make_engine()
        src, dst = engine.snapshot_pair(
            front,
            section=section,
            batch_size=BATCH_SIZE,
            log=lambda msg: append_log(msg, "INFO", context),
        )
        append_log("Normalizando e comparando os objetos coletados", "INFO", context)
        result = engine.response(section, src, dst, front)
        result["trace_id"] = trace_id
        result["runtime"] = {
            "batch_size": BATCH_SIZE,
            "api_timeout_seconds": API_TIMEOUT,
            "cache_ttl_seconds": CACHE_TTL,
        }
        elapsed = time.monotonic() - started
        append_log(
            f"Concluído em {elapsed:.1f}s; Z1 hosts={len(src.hosts)}, Z2 hosts={len(dst.hosts)}, linhas={result['counts']['total']}",
            "INFO",
            context,
        )
        put_cached(front, section, result)
        return result
    except Exception as exc:
        elapsed = time.monotonic() - started
        append_log(f"FALHA após {elapsed:.1f}s: {type(exc).__name__}: {exc}", "ERROR", context)
        for line in traceback.format_exc().splitlines()[-12:]:
            append_log(line, "ERROR", context)
        raise RuntimeError(f"[{trace_id}] {exc}") from exc


def filter_rows(
    rows: list[dict[str, Any]],
    query: str,
    status: str,
    only_warnings: bool,
) -> list[dict[str, Any]]:
    q = query.strip().lower()
    out: list[dict[str, Any]] = []
    for row in rows:
        if status != "all" and row.get("status") != status:
            continue
        if only_warnings and not row.get("warning"):
            continue
        if q:
            hay = " ".join(
                [
                    str(row.get("host") or ""),
                    str(row.get("name") or ""),
                    str(row.get("key") or ""),
                    str((row.get("source") or {}).get("root_template") or ""),
                    str((row.get("target") or {}).get("root_template") or ""),
                    json.dumps(row.get("differences") or [], ensure_ascii=False, default=str),
                ]
            ).lower()
            if q not in hay:
                continue
        out.append(row)
    return out


def row_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"total": len(rows), "equal": 0, "different": 0, "missing": 0, "extra": 0, "warning": 0}
    for row in rows:
        status = row.get("status")
        if status in counts:
            counts[status] += 1
        if row.get("warning"):
            counts["warning"] += 1
    return counts


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "zabbix-environment-compare",
        "version": VERSION,
        "cache_ttl_seconds": CACHE_TTL,
        "batch_size": BATCH_SIZE,
        "api_timeout_seconds": API_TIMEOUT,
        "max_section_cache_entries": MAX_CACHE_ENTRIES,
    }


@app.get("/api/logs")
def logs(after: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=2000)) -> dict[str, Any]:
    with _lock:
        entries = [x for x in _console if int(x["seq"]) > after]
        entries = entries[-limit:]
        latest = _log_seq
    return {"entries": entries, "latest_seq": latest, "limit": LOG_LIMIT}


@app.delete("/api/logs")
def clear_logs() -> dict[str, Any]:
    global _log_seq
    with _lock:
        _console.clear()
        _log_seq = 0
    append_log("Console limpa pelo usuário", "INFO", "console")
    return {"ok": True}


@app.get("/api/config", response_model=ConnectionsModel)
def get_config() -> dict[str, Any]:
    return load_settings()["connections"]


@app.put("/api/config", response_model=ConnectionsModel)
def put_config(config: ConnectionsModel) -> dict[str, Any]:
    settings = load_settings()
    settings["connections"] = config.model_dump()
    save_settings(settings)
    append_log("Conexões atualizadas; cache limpo", "INFO", "settings")
    return settings["connections"]


@app.post("/api/test-connections")
def test_connections() -> dict[str, Any]:
    result: dict[str, Any] = {}
    for side in ("source", "target"):
        try:
            client = make_client(side)
            version = client.version()
            client.login()
            result[side] = {"ok": True, "version": version}
        except Exception as exc:
            result[side] = {"ok": False, "error": str(exc)}
    return result


@app.get("/api/groups")
def groups() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for side in ("source", "target"):
        try:
            cli = make_client(side)
            rows = cli.call("hostgroup.get", {"output": ["groupid", "name"], "sortfield": "name"})
            out[side] = {"ok": True, "groups": [r["name"] for r in rows]}
        except Exception as exc:
            out[side] = {"ok": False, "groups": [], "error": str(exc)}
    return out


@app.get("/api/fronts")
def list_fronts() -> dict[str, Any]:
    fronts = [ComparisonFrontModel(**x).model_dump() for x in load_settings().get("fronts", [])]
    return {"fronts": fronts}


@app.post("/api/fronts")
def create_front(front: ComparisonFrontModel) -> dict[str, Any]:
    settings = load_settings()
    payload = front.model_dump()
    payload["id"] = payload.get("id") or str(uuid.uuid4())
    if any(f.get("id") == payload["id"] for f in settings.get("fronts", [])):
        raise HTTPException(status_code=409, detail="Já existe uma frente com esse ID")
    settings.setdefault("fronts", []).append(payload)
    save_settings(settings)
    return payload


@app.put("/api/fronts/{front_id}")
def update_front(front_id: str, front: ComparisonFrontModel) -> dict[str, Any]:
    settings = load_settings()
    payload = front.model_dump()
    payload["id"] = front_id
    for idx, current in enumerate(settings.get("fronts", [])):
        if current.get("id") == front_id:
            settings["fronts"][idx] = payload
            save_settings(settings)
            return payload
    raise HTTPException(status_code=404, detail="Frente de comparação não encontrada")


@app.delete("/api/fronts/{front_id}")
def delete_front(front_id: str) -> dict[str, Any]:
    settings = load_settings()
    before = len(settings.get("fronts", []))
    settings["fronts"] = [f for f in settings.get("fronts", []) if f.get("id") != front_id]
    if len(settings["fronts"]) == before:
        raise HTTPException(status_code=404, detail="Frente de comparação não encontrada")
    save_settings(settings)
    return {"ok": True}


@app.post("/api/cache/clear")
def clear_cache() -> dict[str, Any]:
    clear_section_cache()
    append_log("Cache de comparação limpo", "INFO", "cache")
    return {"ok": True}


def _trim_jobs() -> None:
    with _lock:
        while len(_jobs) > MAX_JOB_HISTORY:
            jid, job = _jobs.popitem(last=False)
            key = str(job.get("key") or "")
            if _jobs_by_key.get(key) == jid:
                _jobs_by_key.pop(key, None)


def _run_collection_job(job_id: str, front: ComparisonFrontModel, section: str, refresh: bool) -> None:
    key = cache_key(front, section)
    with _lock:
        job = _jobs[job_id]
        job["status"] = "running"
        job["started_at"] = time.time()
    append_log(f"Job {job_id} iniciado", "INFO", f"job/{front.name}/{section}")
    try:
        result = section_result(front, section, refresh=refresh)
        with _lock:
            job = _jobs[job_id]
            job["status"] = "completed"
            job["finished_at"] = time.time()
            job["trace_id"] = result.get("trace_id")
            job["counts"] = result.get("counts")
            job["host_counts"] = result.get("host_counts")
        append_log(f"Job {job_id} concluído", "INFO", f"job/{front.name}/{section}")
    except Exception as exc:
        with _lock:
            job = _jobs[job_id]
            job["status"] = "failed"
            job["finished_at"] = time.time()
            job["error"] = str(exc)
        append_log(f"Job {job_id} falhou: {exc}", "ERROR", f"job/{front.name}/{section}")
    finally:
        with _lock:
            if _jobs_by_key.get(key) == job_id:
                _jobs_by_key.pop(key, None)
        _trim_jobs()


@app.post("/api/collect/{front_id}/{section}")
def collect(front_id: str, section: str, refresh: bool = Query(False)) -> dict[str, Any]:
    allowed = {"hosts", "templates", "items", "triggers", "discoveries", "tags", "macros", "data", "events", "problems", "interfaces", "unsupported", "lld_health"}
    if section not in allowed:
        raise HTTPException(status_code=404, detail=f"Seção inválida: {section}")
    front = get_front(front_id)
    if not refresh:
        cached = get_cached(front, section)
        if cached is not None:
            return {
                "status": "completed",
                "cached": True,
                "front_id": front_id,
                "section": section,
                "trace_id": cached.get("trace_id"),
                "counts": cached.get("counts"),
            }

    key = cache_key(front, section)
    with _lock:
        existing_id = _jobs_by_key.get(key)
        if existing_id:
            existing = _jobs.get(existing_id)
            if existing and existing.get("status") in {"queued", "running"}:
                return dict(existing)
        job_id = uuid.uuid4().hex[:12]
        job = {
            "id": job_id,
            "key": key,
            "front_id": front_id,
            "front_name": front.name,
            "section": section,
            "status": "queued",
            "refresh": refresh,
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "error": None,
            "cached": False,
        }
        _jobs[job_id] = job
        _jobs_by_key[key] = job_id
    thread = threading.Thread(target=_run_collection_job, args=(job_id, front, section, refresh), daemon=True, name=f"zbx-collect-{job_id}")
    thread.start()
    return dict(job)


@app.get("/api/collect/jobs/{job_id}")
def collect_job(job_id: str) -> dict[str, Any]:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job não encontrado (o backend pode ter reiniciado ou o histórico expirou)")
        return dict(job)


@app.get("/api/collect/status/{front_id}/{section}")
def collect_status(front_id: str, section: str) -> dict[str, Any]:
    front = get_front(front_id)
    cached = get_cached(front, section)
    key = cache_key(front, section)
    with _lock:
        job_id = _jobs_by_key.get(key)
        job = dict(_jobs[job_id]) if job_id and job_id in _jobs else None
    return {"cached": cached is not None, "job": job, "generated_at": cached.get("generated_at") if cached else None}


@app.get("/api/compare/{front_id}/{section}")
def compare(
    front_id: str,
    section: str,
    refresh: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(200, ge=25, le=1000),
    query: str = Query("", max_length=500),
    status: str = Query("all"),
    only_warnings: bool = Query(False),
) -> dict[str, Any]:
    allowed = {"hosts", "templates", "items", "triggers", "discoveries", "tags", "macros", "data", "events", "problems", "interfaces", "unsupported", "lld_health"}
    if section not in allowed:
        raise HTTPException(status_code=404, detail=f"Seção inválida: {section}")
    if status not in {"all", "equal", "different", "missing", "extra"}:
        raise HTTPException(status_code=422, detail="status inválido")
    front = get_front(front_id)
    try:
        if refresh:
            # Backward-compatible synchronous path. The portal does not use it;
            # it uses /api/collect so reverse-proxy timeouts cannot kill a long job.
            result = section_result(front, section, refresh=True)
        else:
            result = get_cached(front, section)
            if result is None:
                raise HTTPException(status_code=409, detail="Seção ainda não coletada. Inicie POST /api/collect/{front_id}/{section}.")
        rows = filter_rows(result.get("rows", []), query, status, only_warnings)
        total = len(rows)
        pages = max(1, math.ceil(total / page_size))
        if page > pages and total:
            page = pages
        start = (page - 1) * page_size
        end = start + page_size
        payload = {k: v for k, v in result.items() if k != "rows"}
        payload["rows"] = rows[start:end]
        payload["filtered_counts"] = row_counts(rows)
        payload["pagination"] = {
            "page": page,
            "page_size": page_size,
            "filtered_total": total,
            "pages": pages,
            "from": start + 1 if total else 0,
            "to": min(end, total),
        }
        payload["cache"] = {
            "ttl_seconds": CACHE_TTL,
            "section_cached": True,
            "max_entries": MAX_CACHE_ENTRIES,
        }
        return payload
    except HTTPException:
        raise
    except Exception as exc:
        append_log(f"Resposta 502 para {front.name}/{section}: {exc}", "ERROR", "http")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
