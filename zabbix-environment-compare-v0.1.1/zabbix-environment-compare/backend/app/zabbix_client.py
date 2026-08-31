from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


class ZabbixAPIError(RuntimeError):
    pass


@dataclass
class Connection:
    name: str
    url: str
    username: str = ""
    password: str = ""
    token: str = ""
    verify_ssl: bool = True


class ZabbixClient:
    """Small JSON-RPC client reused from Zabbix Sync Manager.

    It supports both API tokens and user/password sessions. The comparison
    service is read-only; the same client is also used by the optional lab seed.
    """

    def __init__(self, conn: Connection, timeout: float = 60.0):
        self.conn = conn
        self.timeout = timeout
        self._auth: str | None = None
        self._id = 0

    def _request(self, method: str, params: Any, authenticated: bool = True) -> Any:
        self._id += 1
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
            "id": self._id,
        }
        headers = {"Content-Type": "application/json-rpc"}
        if authenticated:
            if self.conn.token:
                headers["Authorization"] = f"Bearer {self.conn.token}"
            else:
                if self._auth is None:
                    self.login()
                # Zabbix 7.0 accepts auth in the JSON-RPC body; API token is
                # sent via Authorization header.
                payload["auth"] = self._auth

        try:
            with httpx.Client(verify=self.conn.verify_ssl, timeout=self.timeout) as client:
                response = client.post(self.conn.url, json=payload, headers=headers)
                response.raise_for_status()
                data = response.json()
        except Exception as exc:  # httpx + JSON failures
            raise ZabbixAPIError(f"Falha HTTP em {self.conn.name}: {exc}") from exc

        if "error" in data:
            err = data["error"]
            raise ZabbixAPIError(
                f"{self.conn.name} / {method}: {err.get('message', 'API error')} - {err.get('data', '')}"
            )
        return data.get("result")

    def login(self) -> str:
        if self.conn.token:
            return self.conn.token
        if not self.conn.username:
            raise ZabbixAPIError(f"Credenciais não configuradas para {self.conn.name}")
        self._auth = self._request(
            "user.login",
            {"username": self.conn.username, "password": self.conn.password},
            authenticated=False,
        )
        return self._auth

    def call(self, method: str, params: Any | None = None) -> Any:
        return self._request(method, params if params is not None else {}, authenticated=True)

    def version(self) -> str:
        return self._request("apiinfo.version", {}, authenticated=False)
