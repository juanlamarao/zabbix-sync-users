from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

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

    The compare service is read-only.  Calls are instrumented so the portal
    console can expose slow/failing API methods without logging credentials.
    """

    def __init__(
        self,
        conn: Connection,
        timeout: float = 180.0,
        log: Callable[[str], None] | None = None,
    ):
        self.conn = conn
        self.timeout = timeout
        self.log = log
        self._auth: str | None = None
        self._id = 0

    def _write_log(self, message: str) -> None:
        if self.log:
            self.log(f"{self.conn.name}: {message}")

    @staticmethod
    def _result_size(value: Any) -> str:
        if isinstance(value, list):
            return f"{len(value)} registro(s)"
        if isinstance(value, dict):
            return f"objeto com {len(value)} campo(s)"
        return "resultado escalar"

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
                payload["auth"] = self._auth

        started = time.monotonic()
        self._write_log(f"→ {method}")
        try:
            timeout = httpx.Timeout(self.timeout, connect=min(self.timeout, 30.0))
            with httpx.Client(verify=self.conn.verify_ssl, timeout=timeout) as client:
                response = client.post(self.conn.url, json=payload, headers=headers)
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException as exc:
            elapsed = time.monotonic() - started
            self._write_log(f"✖ {method} timeout após {elapsed:.1f}s")
            raise ZabbixAPIError(
                f"Timeout em {self.conn.name} / {method} após {elapsed:.1f}s. "
                "Reduza ZABBIX_BATCH_SIZE ou aumente ZABBIX_API_TIMEOUT_SECONDS."
            ) from exc
        except Exception as exc:  # httpx + JSON failures
            elapsed = time.monotonic() - started
            self._write_log(f"✖ {method} falhou após {elapsed:.1f}s: {type(exc).__name__}: {exc}")
            raise ZabbixAPIError(f"Falha HTTP em {self.conn.name} / {method}: {exc}") from exc

        elapsed = time.monotonic() - started
        if "error" in data:
            err = data["error"]
            text = f"{err.get('message', 'API error')} - {err.get('data', '')}"
            self._write_log(f"✖ {method} API error após {elapsed:.1f}s: {text}")
            raise ZabbixAPIError(f"{self.conn.name} / {method}: {text}")
        result = data.get("result")
        self._write_log(f"✓ {method} {self._result_size(result)} em {elapsed:.1f}s")
        return result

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
