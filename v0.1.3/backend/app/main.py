from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .zabbix_sync import Connection, Snapshot, SyncEngine, ZabbixAPIError, ZabbixClient

app = FastAPI(title="Zabbix Sync Manager", version="0.1.3")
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
    """Migrate only known lab URLs from releases <=0.1.1.

    The Zabbix Nginx image listens on port 8080 inside the Docker network.
    Existing real/custom URLs are deliberately left untouched.
    """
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
            pass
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


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "zabbix-sync-manager", "version": "0.1.3"}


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
            ],
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/preview")
def preview(body: SelectionModel) -> dict[str, Any]:
    try:
        return engine().preview(body.selections, body.auto_dependencies, body.temporary_password)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/sync")
def sync(body: SelectionModel) -> dict[str, Any]:
    try:
        return engine().sync(body.selections, body.auto_dependencies, body.temporary_password)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
