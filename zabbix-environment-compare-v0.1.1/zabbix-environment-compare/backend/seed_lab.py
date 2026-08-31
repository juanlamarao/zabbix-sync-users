from __future__ import annotations

import time
from typing import Any

from app.zabbix_client import Connection, ZabbixClient

SRC_URL = "http://compare-zbx1-web:8080/api_jsonrpc.php"
DST_URL = "http://compare-zbx2-web:8080/api_jsonrpc.php"


def wait_client(name: str, url: str, attempts: int = 180) -> ZabbixClient:
    last: Exception | None = None
    cli = ZabbixClient(Connection(name=name, url=url, username="Admin", password="zabbix", verify_ssl=False))
    for n in range(1, attempts + 1):
        try:
            version = cli.version()
            cli.login()
            print(f"{name} pronto, versão {version}", flush=True)
            return cli
        except Exception as exc:
            last = exc
            if n == 1 or n % 10 == 1:
                print(f"Aguardando {name} ({n}/{attempts}): {exc}", flush=True)
            time.sleep(2)
    raise RuntimeError(f"{name} não ficou pronto: {last}")


def first(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return rows[0] if rows else None


def ensure_group(cli: ZabbixClient, name: str) -> str:
    row = first(cli.call("hostgroup.get", {"output": ["groupid", "name"], "filter": {"name": name}}))
    if row:
        return str(row["groupid"])
    return str(cli.call("hostgroup.create", {"name": name})["groupids"][0])


def ensure_template_group(cli: ZabbixClient, name: str) -> str:
    row = first(cli.call("templategroup.get", {"output": ["groupid", "name"], "filter": {"name": name}}))
    if row:
        return str(row["groupid"])
    return str(cli.call("templategroup.create", {"name": name})["groupids"][0])


def ensure_template(
    cli: ZabbixClient, host: str, name: str, groupid: str,
    parent_templateids: list[str] | None = None, description: str = "",
    tags: list[dict[str, str]] | None = None,
) -> str:
    row = first(cli.call("template.get", {"output": ["templateid", "host"], "filter": {"host": host}}))
    if row:
        tid = str(row["templateid"])
        payload: dict[str, Any] = {
            "templateid": tid,
            "name": name,
            "description": description,
            "groups": [{"groupid": groupid}],
            "tags": tags or [],
            "templates": [{"templateid": x} for x in (parent_templateids or [])],
        }
        cli.call("template.update", payload)
        return tid
    payload: dict[str, Any] = {
        "host": host,
        "name": name,
        "description": description,
        "groups": [{"groupid": groupid}],
        "tags": tags or [],
    }
    if parent_templateids:
        payload["templates"] = [{"templateid": x} for x in parent_templateids]
    return str(cli.call("template.create", payload)["templateids"][0])


def link_host_template(cli: ZabbixClient, hostid: str, templateid: str) -> None:
    # host.massadd is additive and therefore safe for an idempotent lab seed.
    cli.call("host.massadd", {"hosts": [{"hostid": hostid}], "templates": [{"templateid": templateid}]})


def ensure_host(
    cli: ZabbixClient,
    host: str,
    visible: str,
    groupids: list[str],
    ip: str,
    tags: list[dict[str, str]],
    macros: list[dict[str, str]],
) -> str:
    row = first(cli.call("host.get", {"output": ["hostid", "host"], "filter": {"host": host}}))
    if row:
        return str(row["hostid"])
    payload = {
        "host": host,
        "name": visible,
        "groups": [{"groupid": x} for x in groupids],
        "interfaces": [{"type": 1, "main": 1, "useip": 1, "ip": ip, "dns": "", "port": "10050"}],
        "tags": tags,
        "macros": macros,
    }
    return str(cli.call("host.create", payload)["hostids"][0])


def ensure_item(cli: ZabbixClient, hostid: str, name: str, key: str, item_type: int = 2, value_type: int = 3) -> str:
    row = first(cli.call("item.get", {"output": ["itemid", "key_"], "hostids": [hostid], "filter": {"key_": key}}))
    if row:
        return str(row["itemid"])
    payload: dict[str, Any] = {
        "hostid": hostid,
        "name": name,
        "key_": key,
        "type": item_type,
        "value_type": value_type,
        "history": "7d",
    }
    if item_type == 2:
        payload["trapper_hosts"] = "0.0.0.0/0"
    if item_type in (5,):
        payload["delay"] = "30s"
    return str(cli.call("item.create", payload)["itemids"][0])


def ensure_trigger(cli: ZabbixClient, host: str, description: str, expression: str, priority: int) -> str:
    rows = cli.call("trigger.get", {
        "output": ["triggerid", "description"],
        "filter": {"description": description},
        "selectHosts": ["host", "name"],
    })
    for row in rows:
        if any(h.get("host") == host for h in row.get("hosts", [])):
            return str(row["triggerid"])
    return str(cli.call("trigger.create", {
        "description": description,
        "expression": expression,
        "priority": priority,
        "manual_close": 1,
        "tags": [{"tag": "lab", "value": "comparison"}],
    })["triggerids"][0])


def ensure_lld(
    cli: ZabbixClient, hostid: str, name: str, key: str, lifetime: str,
    filter_value: str, macro_path: str, override_value: str,
) -> str:
    row = first(cli.call("discoveryrule.get", {"output": ["itemid", "key_"], "hostids": [hostid], "filter": {"key_": key}}))
    common = {
        "name": name,
        "lifetime": lifetime,
        "lifetime_type": 0,
        "enabled_lifetime": "0",
        "enabled_lifetime_type": 2,
        "filter": {
            "evaltype": 0,
            "conditions": [{"macro": "{#NAME}", "operator": 8, "value": filter_value}],
        },
        "lld_macro_paths": [{"lld_macro": "{#DEVICE}", "path": macro_path}],
        "overrides": [{
            "name": "LAB override",
            "step": 1,
            "stop": 0,
            "filter": {
                "evaltype": 0,
                "conditions": [{"macro": "{#NAME}", "operator": 8, "value": override_value}],
            },
            "operations": [{
                "operationobject": 0,
                "operator": 2,
                "value": "LAB",
                "opstatus": {"status": 0},
            }],
        }],
    }
    if row:
        itemid = str(row["itemid"])
        cli.call("discoveryrule.update", {"itemid": itemid, **common})
        return itemid
    return str(cli.call("discoveryrule.create", {
        "hostid": hostid,
        "key_": key,
        "type": 2,
        "trapper_hosts": "0.0.0.0/0",
        **common,
    })["itemids"][0])


def push(cli: ZabbixClient, host: str, key: str, value: Any, clock: int) -> None:
    try:
        result = cli.call("history.push", {"host": host, "key": key, "value": value, "clock": clock})
        print(f"history.push {cli.conn.name} {host}/{key}: {result}", flush=True)
    except Exception as exc:
        print(f"AVISO history.push {cli.conn.name} {host}/{key}: {exc}", flush=True)


def seed_side(cli: ZabbixClient, target: bool) -> None:
    g_network = ensure_group(cli, "LAB/Network")
    g_shared = ensure_group(cli, "LAB/Shared")
    tg = ensure_template_group(cli, "LAB/Templates")
    root = ensure_template(
        cli, "LAB Template Root", "LAB Template Root", tg,
        description="base-source" if not target else "base-target-different",
        tags=[{"tag": "layer", "value": "root"}],
    )
    level2 = ensure_template(
        cli, "LAB Template Layer 2", "LAB Template Layer 2", tg, [root],
        tags=[{"tag": "layer", "value": "2"}],
    )
    level3 = ensure_template(
        cli, "LAB Template Layer 3", "LAB Template Layer 3", tg, [level2],
        tags=[{"tag": "layer", "value": "3"}],
    )
    level4 = ensure_template(
        cli, "LAB Template Layer 4", "LAB Template Layer 4", tg, [level3],
        tags=[{"tag": "layer", "value": "4"}],
    )
    leaf = ensure_template(
        cli, "LAB Template Network", "LAB Template Network", tg, [level4],
        tags=[{"tag": "layer", "value": "network"}],
    )
    # These entities originate five template levels above the monitored host.
    # They make the lab explicitly validate root-template resolution.
    ensure_item(cli, root, "LAB inherited root metric", "lab.root.metric", 2, 3)
    ensure_trigger(cli, "LAB Template Root", "LAB inherited root trigger", "last(/LAB Template Root/lab.root.metric)>10", 2)

    if not target:
        router = ensure_host(
            cli, "cmp-router-01", "CMP Router 01", [g_network, g_shared], "192.0.2.10",
            [{"tag": "environment", "value": "lab"}, {"tag": "role", "value": "network"}],
            [{"macro": "{$LAB_SITE}", "value": "A"}],
        )
        link_host_template(cli, router, leaf)
        switch = ensure_host(
            cli, "cmp-switch-01", "CMP Switch 01", [g_network], "192.0.2.11",
            [{"tag": "environment", "value": "lab"}], [{"macro": "{$LAB_SITE}", "value": "A"}],
        )
        ensure_item(cli, router, "LAB metric", "lab.metric", 2, 3)
        ensure_item(cli, router, "LAB text", "lab.text", 2, 4)
        ensure_item(cli, router, "LAB only source", "lab.source.only", 2, 3)
        ensure_item(cli, router, "LAB runtime issue probe", "zabbix[invalid]", 2, 3)
        ensure_item(cli, switch, "LAB switch metric", "lab.switch", 2, 3)
        ensure_trigger(cli, "cmp-router-01", "LAB metric high", "last(/cmp-router-01/lab.metric)>50", 3)
        ensure_lld(cli, router, "LAB discovery", "lab.discovery", "7d", "^one$", "$.name", "^one$")
    else:
        router = ensure_host(
            cli, "cmp-router-01", "CMP Router 01", [g_network, g_shared], "192.0.2.20",
            [{"tag": "environment", "value": "lab"}, {"tag": "role", "value": "network"}],
            [{"macro": "{$LAB_SITE}", "value": "B"}],
        )
        link_host_template(cli, router, leaf)
        firewall = ensure_host(
            cli, "cmp-firewall-extra", "CMP Firewall EXTRA", [g_network], "192.0.2.30",
            [{"tag": "environment", "value": "lab"}], [{"macro": "{$LAB_SITE}", "value": "B"}],
        )
        ensure_item(cli, router, "LAB metric DIFFERENT", "lab.metric", 2, 3)
        ensure_item(cli, router, "LAB text", "lab.text", 2, 4)
        # Same logical key, but a Zabbix internal item on target. It should become
        # not supported because the internal key is intentionally invalid. Some
        # patch levels can reject invalid internal keys at create time, so this
        # intentional lab divergence must never prevent the rest of the seed.
        try:
            ensure_item(cli, router, "LAB runtime issue probe", "zabbix[invalid]", 5, 3)
        except Exception as exc:
            print(f"AVISO: não foi possível criar o item intencionalmente quebrado no destino: {exc}", flush=True)
        ensure_item(cli, firewall, "LAB firewall metric", "lab.firewall", 2, 3)
        ensure_trigger(cli, "cmp-router-01", "LAB metric high", "last(/cmp-router-01/lab.metric)>50", 4)
        ensure_lld(cli, router, "LAB discovery", "lab.discovery", "1d", "^two$", "$.device.name", "^two$")


def main() -> None:
    src = wait_client("Zabbix 1 LAB", SRC_URL)
    dst = wait_client("Zabbix 2 LAB", DST_URL)
    seed_side(src, target=False)
    seed_side(dst, target=True)

    # Let configuration cache catch up before pushing values.
    time.sleep(5)
    now = int(time.time())
    push(src, "cmp-router-01", "lab.metric", 123, now - 5)
    push(dst, "cmp-router-01", "lab.metric", 124, now - 5)
    push(src, "cmp-router-01", "lab.text", "same-text", now - 4)
    push(dst, "cmp-router-01", "lab.text", "same-text", now - 4)
    push(src, "cmp-router-01", "zabbix[invalid]", 1, now - 3)
    push(src, "cmp-router-01", "lab.discovery", '{"data":[{"{#NAME}":"one"}]}', now - 2)
    push(dst, "cmp-router-01", "lab.discovery", "not-json", now - 2)

    print("Lab de comparação populado. Aguarde alguns segundos para estados/eventos serem processados.", flush=True)


if __name__ == "__main__":
    main()
