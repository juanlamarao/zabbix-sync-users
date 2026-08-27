from __future__ import annotations

import os
import time

from app.zabbix_sync import Connection, ZabbixClient, ZabbixAPIError


LAB_USER_PASSWORD = os.getenv("LAB_USER_PASSWORD", "N7!xQ4@pL2#vR8-k")


def wait_client(name: str, url: str) -> ZabbixClient:
    cli = ZabbixClient(Connection(name=name, url=url, username="Admin", password="zabbix", verify_ssl=False))
    last = None
    for attempt in range(180):
        try:
            ver = cli.version()
            cli.login()
            print(f"{name} pronto, versão {ver}")
            return cli
        except Exception as exc:
            last = exc
            if attempt % 10 == 0:
                print(f"Aguardando {name} ({attempt + 1}/180): {exc}")
            time.sleep(3)
    raise RuntimeError(f"{name} não ficou pronto: {last}")


def first_id(result: dict, key: str) -> str:
    return str(result[key][0])


def get_by_name(cli: ZabbixClient, method: str, field: str, name: str):
    rows = cli.call(method, {"output": "extend", "filter": {field: name}})
    return rows[0] if rows else None


def seed_source(cli: ZabbixClient):
    role = get_by_name(cli, "role.get", "name", "SYNC - NOC Operator")
    if not role:
        rid = first_id(cli.call("role.create", {
            "name": "SYNC - NOC Operator",
            "type": 1,
            "rules": {
                "ui": [
                    {"name": "monitoring.dashboard", "status": 1},
                    {"name": "monitoring.problems", "status": 1},
                    {"name": "monitoring.hosts", "status": 1}
                ]
            }
        }), "roleids")
    else:
        rid = str(role["roleid"])

    grp = get_by_name(cli, "usergroup.get", "name", "SYNC - NOC")
    if not grp:
        gid = first_id(cli.call("usergroup.create", {
            "name": "SYNC - NOC",
            "gui_access": 0,
            "users_status": 0,
            "debug_mode": 1
        }), "usrgrpids")
    else:
        gid = str(grp["usrgrpid"])

    mt = get_by_name(cli, "mediatype.get", "name", "SYNC - Webhook Demo")
    if not mt:
        mtid = first_id(cli.call("mediatype.create", {
            "type": 4,
            "name": "SYNC - Webhook Demo",
            "status": 1,
            "script": "return 'SYNC-DEMO';",
            "parameters": [
                {"name": "Endpoint", "value": "https://example.invalid/zabbix-sync"}
            ],
            "description": "Objeto de validação criado automaticamente pelo laboratório"
        }), "mediatypeids")
    else:
        mtid = str(mt["mediatypeid"])

    script = get_by_name(cli, "script.get", "name", "SYNC - Echo Host")
    if not script:
        sid = first_id(cli.call("script.create", {
            "name": "SYNC - Echo Host",
            "type": 0,
            "scope": 2,
            "command": "echo {HOST.NAME}",
            "execute_on": 1,
            "host_access": 2,
            "usrgrpid": gid,
            "description": "Script de validação do Zabbix Sync Manager"
        }), "scriptids")
    else:
        sid = str(script["scriptid"])

    user = get_by_name(cli, "user.get", "username", "sync.demo")
    if not user:
        cli.call("user.create", {
            "username": "sync.demo",
            "passwd": LAB_USER_PASSWORD,
            "name": "Sync",
            "surname": "Demo",
            "roleid": rid,
            "usrgrps": [{"usrgrpid": gid}],
            "medias": [{
                "mediatypeid": mtid,
                "sendto": "demo",
                "active": 0,
                "severity": 63,
                "period": "1-7,00:00-24:00"
            }]
        })

    action = get_by_name(cli, "action.get", "name", "SYNC - Notify Demo")
    if not action:
        cli.call("action.create", {
            "name": "SYNC - Notify Demo",
            "eventsource": 0,
            "status": 1,
            "esc_period": "1h",
            "pause_suppressed": 1,
            "notify_if_canceled": 1,
            "filter": {"evaltype": 0, "conditions": []},
            "operations": [{
                "operationtype": 0,
                "opmessage": {"default_msg": 1, "mediatypeid": mtid},
                "opmessage_grp": [{"usrgrpid": gid}]
            }],
            "recovery_operations": [],
            "update_operations": []
        })

    print("Zabbix 1 populado com objetos SYNC de validação.")


def seed_target(cli: ZabbixClient):
    # Um objeto com o mesmo nome mas diferente para validar o fluxo de UPDATE.
    mt = get_by_name(cli, "mediatype.get", "name", "SYNC - Webhook Demo")
    if not mt:
        cli.call("mediatype.create", {
            "type": 4,
            "name": "SYNC - Webhook Demo",
            "status": 1,
            "script": "return 'TARGET-OLD';",
            "parameters": [{"name": "Endpoint", "value": "https://old.invalid"}],
            "description": "Versão divergente proposital para testar UPDATE"
        })
    print("Zabbix 2 preparado com uma divergência proposital.")


if __name__ == "__main__":
    src = wait_client("Zabbix 1", "http://zbx1-web:8080/api_jsonrpc.php")
    dst = wait_client("Zabbix 2", "http://zbx2-web:8080/api_jsonrpc.php")
    seed_source(src)
    seed_target(dst)
