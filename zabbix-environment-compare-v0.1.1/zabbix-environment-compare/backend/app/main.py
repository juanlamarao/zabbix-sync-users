from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from .comparison import ComparisonEngine, ScopedSnapshot
from .models import ComparisonFrontModel, ConnectionsModel
from .zabbix_client import Connection, ZabbixClient

VERSION = "0.1.1"
SETTINGS_PATH = Path(os.getenv("SETTINGS_PATH", "/data/settings.json"))
CACHE_TTL = int(os.getenv("CACHE_TTL_SECONDS", "45"))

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
_snapshot_cache: dict[str, tuple[float, ScopedSnapshot, ScopedSnapshot]] = {}


def load_settings() -> dict[str, Any]:
    with _lock:
        if SETTINGS_PATH.exists():
            try:
                data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                data.setdefault("connections", DEFAULT_SETTINGS["connections"])
                data.setdefault("fronts", [])
                return data
            except Exception:
                pass
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(json.dumps(DEFAULT_SETTINGS))
        SETTINGS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return data


def save_settings(data: dict[str, Any]) -> None:
    with _lock:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        _snapshot_cache.clear()


def make_client(side: str) -> ZabbixClient:
    cfg = load_settings()["connections"][side]
    return ZabbixClient(Connection(**cfg))


def make_engine() -> ComparisonEngine:
    return ComparisonEngine(make_client("source"), make_client("target"))


def get_front(front_id: str) -> ComparisonFrontModel:
    for raw in load_settings().get("fronts", []):
        if raw.get("id") == front_id:
            return ComparisonFrontModel(**raw)
    raise HTTPException(status_code=404, detail="Frente de comparação não encontrada")


def snapshot_pair(front: ComparisonFrontModel, refresh: bool = False) -> tuple[ScopedSnapshot, ScopedSnapshot]:
    cache_key = front.id
    with _lock:
        cached = _snapshot_cache.get(cache_key)
        if cached and not refresh and time.time() - cached[0] <= CACHE_TTL:
            return cached[1], cached[2]
    pair = make_engine().snapshot_pair(front)
    with _lock:
        _snapshot_cache[cache_key] = (time.time(), pair[0], pair[1])
    return pair


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "zabbix-environment-compare", "version": VERSION, "cache_ttl_seconds": CACHE_TTL}


@app.get("/api/config", response_model=ConnectionsModel)
def get_config() -> dict[str, Any]:
    return load_settings()["connections"]


@app.put("/api/config", response_model=ConnectionsModel)
def put_config(config: ConnectionsModel) -> dict[str, Any]:
    settings = load_settings()
    settings["connections"] = config.model_dump()
    save_settings(settings)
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
    with _lock:
        _snapshot_cache.clear()
    return {"ok": True}


@app.get("/api/compare/{front_id}/{section}")
def compare(front_id: str, section: str, refresh: bool = Query(False)) -> dict[str, Any]:
    allowed = {"hosts", "templates", "items", "triggers", "discoveries", "tags", "macros", "data", "events", "problems", "interfaces", "unsupported", "lld_health"}
    if section not in allowed:
        raise HTTPException(status_code=404, detail=f"Seção inválida: {section}")
    front = get_front(front_id)
    try:
        src, dst = snapshot_pair(front, refresh=refresh)
        return make_engine().response(section, src, dst, front)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
