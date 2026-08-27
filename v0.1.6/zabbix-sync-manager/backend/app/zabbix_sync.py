from __future__ import annotations

import copy
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Iterable

import httpx


logger = logging.getLogger("zabbix_sync")


class ZabbixAPIError(RuntimeError):
    pass


class UnresolvedReference(ZabbixAPIError):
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
    def __init__(self, conn: Connection, timeout: float = 40.0):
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
                payload["auth"] = self._auth

        try:
            with httpx.Client(verify=self.conn.verify_ssl, timeout=self.timeout) as client:
                r = client.post(self.conn.url, json=payload, headers=headers)
                r.raise_for_status()
                data = r.json()
        except Exception as exc:
            logger.exception("Falha HTTP em %s ao executar %s", self.conn.name, method)
            raise ZabbixAPIError(f"Falha HTTP em {self.conn.name}: {exc}") from exc

        if "error" in data:
            err = data["error"]
            message = f"{self.conn.name} / {method}: {err.get('message', 'API error')} - {err.get('data', '')}"
            logger.error(message)
            raise ZabbixAPIError(message)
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


READONLY_USER_FIELDS = {
    "userid",
    "attempt_clock",
    "attempt_failed",
    "attempt_ip",
    "provisioned",
    "ts_provisioned",
    "userdirectoryid",
}

USER_WRITABLE_FIELDS = {
    "username", "roleid", "autologin", "autologout", "lang", "name", "refresh",
    "rows_per_page", "surname", "theme", "url", "timezone",
}
USER_MEDIA_WRITABLE_FIELDS = {"mediatypeid", "sendto", "active", "severity", "period"}


def _index(items: Iterable[dict[str, Any]], id_key: str, name_key: str = "name") -> tuple[dict[str, str], dict[str, str]]:
    id_to_name: dict[str, str] = {}
    name_to_id: dict[str, str] = {}
    for item in items:
        iid = str(item.get(id_key, ""))
        name = str(item.get(name_key, ""))
        if iid:
            id_to_name[iid] = name
        if name and name not in name_to_id:
            name_to_id[name] = iid
    return id_to_name, name_to_id


def _deep_sort(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _deep_sort(value[k]) for k in sorted(value)}
    if isinstance(value, list):
        normalized = [_deep_sort(v) for v in value]
        try:
            return sorted(normalized, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        except Exception:
            return normalized
    return value


def _clean_empty_secret(payload: dict[str, Any], key: str = "passwd") -> None:
    if key in payload and payload.get(key) in ("", None, "******", "********"):
        payload.pop(key, None)


def _script_key(item: dict[str, Any]) -> str:
    """Portable logical identity for scripts.

    Zabbix 7.0 enforces script uniqueness by (name, menu_path), not by scriptid
    and not always by name alone. Keep that same logical key between instances.
    """
    name = str(item.get("name", ""))
    menu_path = str(item.get("menu_path", "")).strip("/")
    return f"{menu_path} / {name}" if menu_path else name


MEDIA_COMMON_FIELDS = {
    "name", "type", "status", "maxsessions", "maxattempts", "attempt_interval",
    "description", "message_templates",
}
MEDIA_TYPE_FIELDS = {
    0: {
        "provider", "smtp_server", "smtp_port", "smtp_helo", "smtp_email",
        "smtp_security", "smtp_verify_peer", "smtp_verify_host",
        "smtp_authentication", "username", "passwd", "message_format", "content_type",
    },
    1: {"exec_path", "parameters"},
    2: {"gsm_modem"},
    4: {
        "script", "timeout", "process_tags", "show_event_menu", "event_menu_url",
        "event_menu_name", "parameters",
    },
}

SCRIPT_COMMON_FIELDS = {"name", "type", "scope", "description"}
SCRIPT_TYPE_FIELDS = {
    0: {"command", "execute_on"},
    1: {"command"},
    2: {"command", "authtype", "username", "password", "publickey", "privatekey", "port"},
    3: {"command", "username", "password", "port"},
    5: {"command", "timeout", "parameters"},
    6: {"url", "new_window"},
}
SCRIPT_MANUAL_FIELDS = {
    "menu_path", "groupid", "usrgrpid", "host_access", "confirmation",
    "manualinput", "manualinput_prompt", "manualinput_validator",
    "manualinput_validator_type", "manualinput_default_value",
}

def _select_fields(src: dict[str, Any], allowed: set[str]) -> dict[str, Any]:
    return {k: copy.deepcopy(v) for k, v in src.items() if k in allowed}

def _sanitize_mediatype(src: dict[str, Any], include_secret: bool = True) -> dict[str, Any]:
    mtype = int(src.get("type", 0))
    p = _select_fields(src, MEDIA_COMMON_FIELDS | MEDIA_TYPE_FIELDS.get(mtype, set()))
    if not include_secret:
        p.pop("passwd", None)
    elif p.get("passwd") in ("", None, "******", "********"):
        p.pop("passwd", None)
    # Event-menu fields only make sense when explicitly enabled.
    if mtype == 4 and str(p.get("show_event_menu", "0")) != "1":
        p.pop("event_menu_url", None)
        p.pop("event_menu_name", None)
    return p

def _sanitize_script(src: dict[str, Any], include_secret: bool = True) -> dict[str, Any]:
    stype = int(src.get("type", 0))
    scope = int(src.get("scope", 1))
    allowed = SCRIPT_COMMON_FIELDS | SCRIPT_TYPE_FIELDS.get(stype, set())
    if scope in (2, 4):
        allowed |= SCRIPT_MANUAL_FIELDS
    p = _select_fields(src, allowed)
    if not include_secret:
        p.pop("password", None)
    elif p.get("password") in ("", None, "******", "********"):
        p.pop("password", None)
    # Fields tied to manual input should not leak into disabled configurations.
    if str(p.get("manualinput", "0")) != "1":
        for key in ("manualinput_prompt", "manualinput_validator", "manualinput_validator_type", "manualinput_default_value"):
            p.pop(key, None)
    return p


class Snapshot:
    CATEGORIES = ("roles", "usergroups", "mediatypes", "scripts", "users", "actions")

    def __init__(self, client: ZabbixClient):
        self.client = client
        self.version = client.version()
        self.roles = client.call("role.get", {"output": "extend", "selectRules": "extend"})
        # Role rules reference frontend modules by database-local moduleid. Fetch
        # module metadata so role rules can be remapped by the stable module `id`
        # (or relative_path as fallback) instead of copying IDs between databases.
        self.modules = client.call(
            "module.get",
            {"output": ["moduleid", "id", "relative_path", "status"]},
        )

        # Role service access lists also contain database-local serviceid values.
        # Fetch only services referenced by roles; target-side lookup can lazily
        # resolve additional services by name when building a payload.
        role_service_ids: set[str] = set()
        for role in self.roles:
            rules = role.get("rules") or {}
            for key in ("services.read.list", "services.write.list"):
                for service_ref in rules.get(key, []):
                    sid = str(service_ref.get("serviceid", ""))
                    if sid:
                        role_service_ids.add(sid)
        self.services = client.call(
            "service.get",
            {"output": ["serviceid", "name"], "serviceids": sorted(role_service_ids)},
        ) if role_service_ids else []

        self.usergroups = client.call(
            "usergroup.get",
            {
                "output": "extend",
                "selectHostGroupRights": "extend",
                "selectTemplateGroupRights": "extend",
                "selectTagFilters": "extend",
            },
        )
        self.mediatypes = client.call(
            "mediatype.get", {"output": "extend", "selectMessageTemplates": "extend"}
        )
        self.scripts = client.call("script.get", {"output": "extend"})
        self.users = client.call(
            "user.get",
            {
                "output": "extend",
                "selectUsrgrps": ["usrgrpid", "name"],
                "selectRole": ["roleid", "name", "type"],
                "selectMedias": "extend",
            },
        )
        self.actions = client.call(
            "action.get",
            {
                "output": "extend",
                "selectFilter": "extend",
                "selectOperations": "extend",
                "selectRecoveryOperations": "extend",
                "selectUpdateOperations": "extend",
                "filter": {"eventsource": 0},
            },
        )

        # Trigger actions may reference a Service directly with conditiontype=27.
        # Those values are serviceids local to the source database, so include the
        # referenced Services in the snapshot and later remap them by Service name.
        action_service_ids: set[str] = set()
        for action in self.actions:
            for cond in action.get("filter", {}).get("conditions", []):
                if str(cond.get("conditiontype")) == "27" and str(cond.get("value", "")):
                    action_service_ids.add(str(cond["value"]))
        known_service_ids = {str(x.get("serviceid", "")) for x in self.services}
        missing_service_ids = sorted(action_service_ids - known_service_ids)
        if missing_service_ids:
            self.services.extend(client.call(
                "service.get",
                {"output": ["serviceid", "name"], "serviceids": missing_service_ids},
            ))

        self.hostgroups = client.call("hostgroup.get", {"output": ["groupid", "name"]})
        self.templategroups = client.call("templategroup.get", {"output": ["groupid", "name"]})

        # External monitoring objects are fetched only when referenced by the
        # configuration being synchronized. This keeps inventory lightweight
        # even on Zabbix installations with very large host/trigger counts.
        host_ids: set[str] = set()
        template_ids: set[str] = set()
        trigger_ids: set[str] = set()
        for action in self.actions:
            for cond in action.get("filter", {}).get("conditions", []):
                ctype = str(cond.get("conditiontype"))
                value = str(cond.get("value", ""))
                if ctype == "1" and value:
                    host_ids.add(value)
                elif ctype == "2" and value:
                    trigger_ids.add(value)
                elif ctype == "13" and value:
                    template_ids.add(value)
            for bucket in ("operations", "recovery_operations", "update_operations"):
                for op in action.get(bucket, []):
                    for ent in op.get("opcommand_hst", []):
                        if ent.get("hostid") and str(ent.get("hostid")) != "0":
                            host_ids.add(str(ent["hostid"]))
                    for ent in op.get("optemplate", []):
                        if ent.get("templateid"):
                            template_ids.add(str(ent["templateid"]))

        self.hosts = client.call("host.get", {"output": ["hostid", "host", "name"], "hostids": sorted(host_ids)}) if host_ids else []
        self.templates = client.call("template.get", {"output": ["templateid", "host", "name"], "templateids": sorted(template_ids)}) if template_ids else []
        self.triggers = client.call(
            "trigger.get",
            {
                "output": ["triggerid", "description", "expression", "recovery_expression"],
                "selectHosts": ["hostid", "host", "name"],
                "triggerids": sorted(trigger_ids),
            },
        ) if trigger_ids else []

        self.by_name: dict[str, dict[str, dict[str, Any]]] = {
            "roles": {x["name"]: x for x in self.roles},
            "usergroups": {x["name"]: x for x in self.usergroups},
            "mediatypes": {x["name"]: x for x in self.mediatypes},
            "scripts": {_script_key(x): x for x in self.scripts},
            "users": {x["username"]: x for x in self.users},
            "actions": {x["name"]: x for x in self.actions},
        }

        self.role_id_name, self.role_name_id = _index(self.roles, "roleid")
        self.module_dbid_key: dict[str, str] = {}
        self.module_key_dbid: dict[str, str] = {}
        for module in self.modules:
            mid = str(module.get("moduleid", ""))
            key = str(module.get("id") or module.get("relative_path") or "")
            if mid and key:
                self.module_dbid_key[mid] = key
                self.module_key_dbid.setdefault(key, mid)
        self.service_id_name: dict[str, str] = {}
        self.service_name_ids: dict[str, list[str]] = {}
        for service in self.services:
            sid = str(service.get("serviceid", ""))
            name = str(service.get("name", ""))
            if sid:
                self.service_id_name[sid] = name
            if sid and name:
                self.service_name_ids.setdefault(name, []).append(sid)
        self.usrgrp_id_name, self.usrgrp_name_id = _index(self.usergroups, "usrgrpid")
        self.mediatype_id_name, self.mediatype_name_id = _index(self.mediatypes, "mediatypeid")
        self.script_id_name: dict[str, str] = {}
        self.script_name_id: dict[str, str] = {}
        for script in self.scripts:
            sid = str(script.get("scriptid", ""))
            key = _script_key(script)
            if sid:
                self.script_id_name[sid] = key
            if sid and key:
                self.script_name_id[key] = sid
        self.user_id_name, self.user_name_id = _index(self.users, "userid", "username")
        self.hostgroup_id_name, self.hostgroup_name_id = _index(self.hostgroups, "groupid")
        self.templategroup_id_name, self.templategroup_name_id = _index(self.templategroups, "groupid")
        self.host_id_name, self.host_name_id = _index(self.hosts, "hostid", "host")
        self.template_id_name, self.template_name_id = _index(self.templates, "templateid", "host")

        self.trigger_id_key: dict[str, str] = {}
        self.trigger_key_ids: dict[str, list[str]] = {}
        for trig in self.triggers:
            key = self._trigger_key(trig)
            tid = str(trig["triggerid"])
            self.trigger_id_key[tid] = key
            self.trigger_key_ids.setdefault(key, []).append(tid)

    @staticmethod
    def _trigger_key(trig: dict[str, Any]) -> str:
        hosts = sorted(
            str(h.get("host") or h.get("name") or h.get("hostid", ""))
            for h in trig.get("hosts", [])
        )
        return f"{'|'.join(hosts)}::{trig.get('description', '')}"

    def ensure_host_id(self, host_name: str) -> str | None:
        if host_name in self.host_name_id:
            return self.host_name_id[host_name]
        rows = self.client.call("host.get", {"output": ["hostid", "host", "name"], "filter": {"host": host_name}})
        if len(rows) == 1:
            row = rows[0]
            iid = str(row["hostid"])
            self.host_name_id[host_name] = iid
            self.host_id_name[iid] = host_name
            return iid
        return None

    def ensure_template_id(self, template_name: str) -> str | None:
        if template_name in self.template_name_id:
            return self.template_name_id[template_name]
        rows = self.client.call("template.get", {"output": ["templateid", "host", "name"], "filter": {"host": template_name}})
        if len(rows) == 1:
            row = rows[0]
            iid = str(row["templateid"])
            self.template_name_id[template_name] = iid
            self.template_id_name[iid] = template_name
            return iid
        return None

    def ensure_service_id(self, service_name: str) -> str | None:
        known = self.service_name_ids.get(service_name, [])
        if len(known) == 1:
            return known[0]
        if len(known) > 1:
            return None
        rows = self.client.call(
            "service.get",
            {"output": ["serviceid", "name"], "filter": {"name": service_name}},
        )
        exact = [row for row in rows if str(row.get("name", "")) == service_name]
        for row in exact:
            sid = str(row.get("serviceid", ""))
            if sid:
                self.service_id_name[sid] = service_name
                self.service_name_ids.setdefault(service_name, []).append(sid)
        ids = self.service_name_ids.get(service_name, [])
        return ids[0] if len(ids) == 1 else None

    def find_trigger_ids_by_key(self, key: str) -> list[str]:
        if key in self.trigger_key_ids:
            return self.trigger_key_ids[key]
        _, description = key.split("::", 1) if "::" in key else ("", key)
        rows = self.client.call(
            "trigger.get",
            {
                "output": ["triggerid", "description", "expression", "recovery_expression"],
                "selectHosts": ["hostid", "host", "name"],
                "filter": {"description": description},
            },
        )
        matches: list[str] = []
        for trig in rows:
            tkey = self._trigger_key(trig)
            tid = str(trig["triggerid"])
            self.trigger_id_key[tid] = tkey
            self.trigger_key_ids.setdefault(tkey, []).append(tid)
            if tkey == key:
                matches.append(tid)
        return matches

    def label_for(self, category: str, item: dict[str, Any]) -> str:
        return item.get("username") if category == "users" else item.get("name", "")

    def canonical(self, category: str, item: dict[str, Any]) -> dict[str, Any]:
        if category == "roles":
            out = {
                "name": item.get("name", ""),
                "type": item.get("type", "1"),
                "rules": copy.deepcopy(item.get("rules", {})),
            }
            # moduleid is local to each Zabbix database. Canonicalize it to the
            # module's stable developer ID so identical roles compare equal even
            # when the numeric IDs differ between environments.
            rules = out.get("rules") or {}
            modules = []
            for module_rule in rules.get("modules", []):
                mid = str(module_rule.get("moduleid", ""))
                if not mid:
                    continue
                key = self.module_dbid_key.get(mid, f"<moduleid:{mid}>")
                modules.append({"module": key, "status": module_rule.get("status", "1")})
            if "modules" in rules:
                rules["modules"] = modules

            # serviceid is also local to each Zabbix database. Compare Roles by
            # service name so equal logical permissions do not look different.
            for service_key in ("services.read.list", "services.write.list"):
                if service_key not in rules:
                    continue
                portable_services = []
                for service_ref in rules.get(service_key, []):
                    sid = str(service_ref.get("serviceid", ""))
                    if not sid:
                        continue
                    portable_services.append({
                        "service": self.service_id_name.get(sid, f"<serviceid:{sid}>")
                    })
                rules[service_key] = portable_services
            out["rules"] = rules
            return _deep_sort(out)

        if category == "usergroups":
            out = {
                "name": item.get("name", ""),
                "gui_access": item.get("gui_access", "0"),
                "users_status": item.get("users_status", "0"),
                "debug_mode": item.get("debug_mode", "0"),
                "hostgroup_rights": [],
                "templategroup_rights": [],
                "tag_filters": [],
            }
            for right in item.get("hostgroup_rights", []):
                out["hostgroup_rights"].append(
                    {"name": self.hostgroup_id_name.get(str(right.get("id")), f"<id:{right.get('id')}>"), "permission": right.get("permission")}
                )
            for right in item.get("templategroup_rights", []):
                out["templategroup_rights"].append(
                    {"name": self.templategroup_id_name.get(str(right.get("id")), f"<id:{right.get('id')}>"), "permission": right.get("permission")}
                )
            for tagf in item.get("tag_filters", []):
                tf = copy.deepcopy(tagf)
                gid = str(tf.pop("groupid", "0"))
                tf["hostgroup"] = self.hostgroup_id_name.get(gid, f"<id:{gid}>")
                out["tag_filters"].append(tf)
            if str(item.get("mfa_status", "0")) != "0":
                out["_mfa_not_migrated"] = True
            if str(item.get("userdirectoryid", "0")) != "0":
                out["_directory_not_migrated"] = True
            return _deep_sort(out)

        if category == "mediatypes":
            # Compare only fields that are writable/relevant for this media type.
            return _deep_sort(_sanitize_mediatype(item, include_secret=False))

        if category == "scripts":
            out = _sanitize_script(item, include_secret=False)
            gid = str(out.pop("usrgrpid", "0"))
            out["usergroup"] = "" if gid == "0" else self.usrgrp_id_name.get(gid, f"<id:{gid}>")
            hgid = str(out.pop("groupid", "0"))
            out["hostgroup"] = "" if hgid == "0" else self.hostgroup_id_name.get(hgid, f"<id:{hgid}>")
            return _deep_sort(out)

        if category == "users":
            out = _select_fields(item, USER_WRITABLE_FIELDS)
            out.pop("roleid", None)
            role = item.get("role") or {}
            out["role"] = role.get("name") or self.role_id_name.get(str(item.get("roleid", "")), "")
            out.pop("usrgrps", None)
            out["usergroups"] = sorted(g.get("name", "") for g in item.get("usrgrps", []))
            medias = []
            for media in item.get("medias", []):
                m = _select_fields(media, USER_MEDIA_WRITABLE_FIELDS)
                mtid = str(m.pop("mediatypeid", "0"))
                m["mediatype"] = self.mediatype_id_name.get(mtid, f"<id:{mtid}>")
                medias.append(m)
            out["medias"] = medias
            out.pop("mediatypes", None)
            return _deep_sort(out)

        if category == "actions":
            return _deep_sort(self._canonical_action(item))

        raise KeyError(category)

    def _canonical_action(self, item: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(item)
        out.pop("actionid", None)
        filt = out.get("filter", {})
        filt.pop("eval_formula", None)
        for cond in filt.get("conditions", []):
            cond.pop("conditionid", None)
            cond.pop("actionid", None)
            ctype = str(cond.get("conditiontype"))
            value = str(cond.get("value", ""))
            if ctype == "0":
                cond["value"] = self.hostgroup_id_name.get(value, f"<id:{value}>")
            elif ctype == "1":
                cond["value"] = self.host_id_name.get(value, f"<id:{value}>")
            elif ctype == "2":
                cond["value"] = self.trigger_id_key.get(value, f"<id:{value}>")
            elif ctype == "13":
                cond["value"] = self.template_id_name.get(value, f"<id:{value}>")
            elif ctype == "27":
                cond["value"] = self.service_id_name.get(value, f"<id:{value}>")
        for bucket in ("operations", "recovery_operations", "update_operations"):
            for op in out.get(bucket, []):
                op.pop("operationid", None)
                op.pop("actionid", None)
                self._canonicalize_operation(op)
        return out

    def _canonicalize_operation(self, op: dict[str, Any]) -> None:
        # action.get already hides most link-table IDs in 7.0, but sanitize
        # defensively so a database-local row ID can never affect comparison.
        nested_readonly_ids = {
            "opmessage_grpid", "opmessage_usrid", "opcommand_hstid",
            "opcommand_grpid", "opgroupid", "optemplateid", "optagid",
            "opconditionid", "conditionid",
        }
        def strip_nested_ids(value: Any) -> None:
            if isinstance(value, dict):
                for key in list(value):
                    if key in nested_readonly_ids or (key == "operationid"):
                        value.pop(key, None)
                    else:
                        strip_nested_ids(value[key])
            elif isinstance(value, list):
                for child in value:
                    strip_nested_ids(child)
        strip_nested_ids(op)

        def one_or_many(value: Any) -> list[dict[str, Any]]:
            if value is None:
                return []
            return value if isinstance(value, list) else [value]

        if "opmessage" in op:
            msgs = one_or_many(op["opmessage"])
            for msg in msgs:
                mtid = str(msg.pop("mediatypeid", "0"))
                msg["mediatype"] = "0" if mtid == "0" else self.mediatype_id_name.get(mtid, f"<id:{mtid}>")
            if not isinstance(op["opmessage"], list) and msgs:
                op["opmessage"] = msgs[0]
        for entry in op.get("opmessage_grp", []):
            iid = str(entry.pop("usrgrpid", ""))
            entry["usergroup"] = self.usrgrp_id_name.get(iid, f"<id:{iid}>")
        for entry in op.get("opmessage_usr", []):
            iid = str(entry.pop("userid", ""))
            entry["user"] = self.user_id_name.get(iid, f"<id:{iid}>")
        if op.get("opcommand"):
            sid = str(op["opcommand"].pop("scriptid", ""))
            op["opcommand"]["script"] = self.script_id_name.get(sid, f"<id:{sid}>")
        for entry in op.get("opcommand_hst", []):
            hid = str(entry.pop("hostid", ""))
            entry["host"] = self.host_id_name.get(hid, f"<id:{hid}>")
        for entry in op.get("opcommand_grp", []):
            gid = str(entry.pop("groupid", ""))
            entry["hostgroup"] = self.hostgroup_id_name.get(gid, f"<id:{gid}>")
        for entry in op.get("opgroup", []):
            gid = str(entry.pop("groupid", ""))
            entry["hostgroup"] = self.hostgroup_id_name.get(gid, f"<id:{gid}>")
        for entry in op.get("optemplate", []):
            tid = str(entry.pop("templateid", ""))
            entry["template"] = self.template_id_name.get(tid, f"<id:{tid}>")

    def inventory_rows(self, target: "Snapshot") -> dict[str, list[dict[str, Any]]]:
        result: dict[str, list[dict[str, Any]]] = {}
        for category in self.CATEGORIES:
            rows = []
            for name, src in sorted(self.by_name[category].items(), key=lambda kv: kv[0].lower()):
                dst = target.by_name[category].get(name)
                if dst is None:
                    status = "missing"
                else:
                    status = "equal" if self.canonical(category, src) == target.canonical(category, dst) else "different"
                notes: list[str] = []
                if category == "users" and dst is None:
                    notes.append("Usuário novo: exige senha temporária; senha do Zabbix 1 não é legível pela API.")
                if category == "roles" and str(src.get("readonly", "0")) == "1":
                    notes.append("Role nativa/read-only: não será sobrescrita; normalmente já existe no destino.")
                if category in ("mediatypes", "scripts"):
                    notes.append("Segredos/senhas não são usados na comparação e podem exigir ajuste manual.")
                rows.append(
                    {
                        "name": name,
                        "status": status,
                        "source_id": self._id_of(category, src),
                        "target_id": self._id_of(category, dst) if dst else None,
                        "notes": notes,
                    }
                )
            result[category] = rows
        return result

    @staticmethod
    def _id_of(category: str, item: dict[str, Any] | None) -> str | None:
        if not item:
            return None
        return {
            "roles": "roleid",
            "usergroups": "usrgrpid",
            "mediatypes": "mediatypeid",
            "scripts": "scriptid",
            "users": "userid",
            "actions": "actionid",
        }.get(category) and str(item.get({
            "roles": "roleid",
            "usergroups": "usrgrpid",
            "mediatypes": "mediatypeid",
            "scripts": "scriptid",
            "users": "userid",
            "actions": "actionid",
        }[category], ""))


def resolve_dependencies(source: Snapshot, selections: dict[str, list[str]], auto: bool) -> tuple[dict[str, set[str]], dict[str, list[str]]]:
    selected: dict[str, set[str]] = {c: set(selections.get(c, [])) for c in Snapshot.CATEGORIES}
    auto_added: dict[str, list[str]] = {c: [] for c in Snapshot.CATEGORIES}
    if not auto:
        return selected, auto_added

    def add(category: str, name: str | None) -> bool:
        if not name or name not in source.by_name[category] or name in selected[category]:
            return False
        selected[category].add(name)
        auto_added[category].append(name)
        return True

    changed = True
    while changed:
        changed = False
        for username in list(selected["users"]):
            user = source.by_name["users"].get(username)
            if not user:
                continue
            role_name = (user.get("role") or {}).get("name") or source.role_id_name.get(str(user.get("roleid", "")))
            changed |= add("roles", role_name)
            for grp in user.get("usrgrps", []):
                changed |= add("usergroups", grp.get("name"))
            for media in user.get("medias", []):
                changed |= add("mediatypes", source.mediatype_id_name.get(str(media.get("mediatypeid", ""))))

        for script_name in list(selected["scripts"]):
            script = source.by_name["scripts"].get(script_name)
            if not script:
                continue
            gid = str(script.get("usrgrpid", "0"))
            if gid != "0":
                changed |= add("usergroups", source.usrgrp_id_name.get(gid))

        for action_name in list(selected["actions"]):
            action = source.by_name["actions"].get(action_name)
            if not action:
                continue
            for bucket in ("operations", "recovery_operations", "update_operations"):
                for op in action.get(bucket, []):
                    msg = op.get("opmessage")
                    msgs = msg if isinstance(msg, list) else ([msg] if isinstance(msg, dict) else [])
                    for m in msgs:
                        mtid = str(m.get("mediatypeid", "0"))
                        if mtid != "0":
                            changed |= add("mediatypes", source.mediatype_id_name.get(mtid))
                    for ent in op.get("opmessage_grp", []):
                        changed |= add("usergroups", source.usrgrp_id_name.get(str(ent.get("usrgrpid", ""))))
                    for ent in op.get("opmessage_usr", []):
                        changed |= add("users", source.user_id_name.get(str(ent.get("userid", ""))))
                    if op.get("opcommand"):
                        changed |= add("scripts", source.script_id_name.get(str(op["opcommand"].get("scriptid", ""))))
    return selected, auto_added


class SyncEngine:
    ORDER = ("roles", "mediatypes", "usergroups", "scripts", "users", "actions")

    def __init__(self, source_client: ZabbixClient, target_client: ZabbixClient):
        self.source_client = source_client
        self.target_client = target_client

    def snapshots(self) -> tuple[Snapshot, Snapshot]:
        return Snapshot(self.source_client), Snapshot(self.target_client)

    @staticmethod
    def _planned_target(target: Snapshot, selected: dict[str, set[str]]) -> Snapshot:
        """Return a shallow target view augmented with IDs for objects planned for creation.

        Preview must understand that internal dependencies (role, user group, media type,
        script, user) may not exist *yet* but will be created earlier in the sync order.
        External monitoring objects (hosts/groups/templates/triggers) are never faked.
        """
        planned = copy.copy(target)
        mappings = {
            "roles": ("role_name_id", "role_id_name"),
            "usergroups": ("usrgrp_name_id", "usrgrp_id_name"),
            "mediatypes": ("mediatype_name_id", "mediatype_id_name"),
            "scripts": ("script_name_id", "script_id_name"),
            "users": ("user_name_id", "user_id_name"),
        }
        for category, (name_attr, id_attr) in mappings.items():
            name_to_id = dict(getattr(target, name_attr))
            id_to_name = dict(getattr(target, id_attr))
            for name in selected.get(category, set()):
                if name not in name_to_id:
                    synthetic = f"__planned__:{category}:{name}"
                    name_to_id[name] = synthetic
                    id_to_name[synthetic] = name
            setattr(planned, name_attr, name_to_id)
            setattr(planned, id_attr, id_to_name)
        return planned

    def preview(self, selections: dict[str, list[str]], auto_dependencies: bool, temporary_password: str = "", log=None) -> dict[str, Any]:
        emit = log or (lambda level, message: None)
        emit("info", "Carregando snapshot do Zabbix 1 e do Zabbix 2...")
        source, target = self.snapshots()
        emit("info", f"Snapshots carregados: origem {source.version}, destino {target.version}.")
        emit("info", "Resolvendo dependências da seleção...")
        selected, auto_added = resolve_dependencies(source, selections, auto_dependencies)
        auto_count = sum(len(v) for v in auto_added.values())
        emit("info", f"Dependências resolvidas; {auto_count} objeto(s) adicionados automaticamente.")
        preview_target = self._planned_target(target, selected)
        rows = []
        for category in self.ORDER:
            category_names = sorted(selected[category], key=str.lower)
            if category_names:
                emit("info", f"Processando {category}: {len(category_names)} item(ns).")
            for name in category_names:
                src = source.by_name[category].get(name)
                if not src:
                    rows.append({"category": category, "name": name, "action": "error", "message": "Não existe no Zabbix 1"})
                    continue
                dst = target.by_name[category].get(name)
                try:
                    payload, warnings = self._payload(category, src, source, preview_target, temporary_password, creating=dst is None)
                    self._validate_payload_target_ids(category, payload, preview_target)
                    emit("debug", f"Proteção de identidade: {category}/{name} validado contra referências do Zabbix 2.")
                    action = "create" if dst is None else ("skip" if source.canonical(category, src) == target.canonical(category, dst) else "update")
                    if category == "roles" and str(src.get("readonly", "0")) == "1":
                        action = "skip" if dst else "blocked"
                        if not dst:
                            warnings.append("Role read-only não pode ser recriada automaticamente.")
                    rows.append({
                        "category": category,
                        "name": name,
                        "action": action,
                        "warnings": warnings,
                        "payload_preview": self._redact(payload),
                    })
                    emit("debug", f"Preview {category}/{name}: {action}.")
                    for warning in warnings:
                        emit("warning", f"{category}/{name}: {warning}")
                except Exception as exc:
                    rows.append({"category": category, "name": name, "action": "blocked", "warnings": [str(exc)]})
                    emit("error", f"Preview bloqueado em {category}/{name}: {exc}")
        blocked = sum(1 for r in rows if r["action"] in ("blocked", "error"))
        emit("success" if blocked == 0 else "warning", f"Preview concluído: {len(rows)} item(ns), {blocked} bloqueado(s).")
        return {
            "versions": {"source": source.version, "target": target.version},
            "auto_added": auto_added,
            "items": rows,
            "blocked": blocked,
        }

    def sync(self, selections: dict[str, list[str]], auto_dependencies: bool, temporary_password: str = "", log=None) -> dict[str, Any]:
        emit = log or (lambda level, message: None)
        emit("info", "Iniciando sincronização Zabbix 1 → Zabbix 2.")
        emit("info", "Carregando snapshot da origem...")
        source = Snapshot(self.source_client)
        emit("info", f"Origem carregada: Zabbix {source.version}.")
        emit("info", "Carregando snapshot do destino...")
        target = Snapshot(self.target_client)
        emit("info", f"Destino carregado: Zabbix {target.version}.")
        selected, auto_added = resolve_dependencies(source, selections, auto_dependencies)
        emit("info", f"Plano contém {sum(len(v) for v in selected.values())} objeto(s) após dependências.")
        results: list[dict[str, Any]] = []

        # Atomic-style preflight for all references we can validate without writing.
        # This prevents a known missing dependency from causing a partially applied plan.
        planned_target = self._planned_target(target, selected)
        preflight_errors: list[dict[str, Any]] = []
        emit("info", "Executando preflight de dependências e payloads...")
        for category in self.ORDER:
            category_names = sorted(selected[category], key=str.lower)
            if category_names:
                emit("info", f"Processando {category}: {len(category_names)} item(ns).")
            for name in category_names:
                src = source.by_name[category].get(name)
                if not src:
                    preflight_errors.append({"category": category, "name": name, "status": "error", "message": "Não existe no Zabbix 1"})
                    continue
                dst = target.by_name[category].get(name)
                try:
                    if category == "roles" and str(src.get("readonly", "0")) == "1" and not dst:
                        raise UnresolvedReference("Role nativa/read-only ausente no destino; não pode ser criada como equivalente read-only.")
                    payload, _ = self._payload(category, src, source, planned_target, temporary_password, creating=dst is None)
                    self._validate_payload_target_ids(category, payload, planned_target)
                    emit("debug", f"Preflight de identidade: {category}/{name} sem IDs locais da origem.")
                except Exception as exc:
                    preflight_errors.append({"category": category, "name": name, "status": "error", "message": str(exc)})
                    emit("error", f"Preflight {category}/{name}: {exc}")

        if preflight_errors:
            emit("error", f"Sincronização bloqueada no preflight: {len(preflight_errors)} erro(s). Nenhuma escrita foi realizada.")
            return {
                "auto_added": auto_added,
                "results": preflight_errors,
                "summary": {"created": 0, "updated": 0, "skipped": 0, "errors": len(preflight_errors)},
                "preflight_blocked": True,
            }

        emit("success", "Preflight concluído sem bloqueios.")
        for category in self.ORDER:
            category_names = sorted(selected[category], key=str.lower)
            if category_names:
                emit("info", f"Aplicando categoria {category}: {len(category_names)} item(ns).")
            for name in category_names:
                src = source.by_name[category].get(name)
                if not src:
                    results.append({"category": category, "name": name, "status": "error", "message": "Não existe no Zabbix 1"})
                    continue
                dst = target.by_name[category].get(name)
                try:
                    if category == "roles" and str(src.get("readonly", "0")) == "1":
                        if dst:
                            results.append({"category": category, "name": name, "status": "skipped", "message": "Role nativa/read-only já existe no destino"})
                            continue
                        raise UnresolvedReference("Role nativa/read-only ausente no destino; não pode ser criada como equivalente read-only.")

                    if dst and source.canonical(category, src) == target.canonical(category, dst):
                        results.append({"category": category, "name": name, "status": "skipped", "message": "Já está equalizado"})
                        continue

                    payload, warnings = self._payload(category, src, source, target, temporary_password, creating=dst is None)
                    self._validate_payload_target_ids(category, payload, target)
                    emit("debug", f"Proteção de identidade validada para {category}/{name}: referências apontam para IDs do Zabbix 2.")
                    if dst is None:
                        method = {
                            "roles": "role.create",
                            "usergroups": "usergroup.create",
                            "mediatypes": "mediatype.create",
                            "scripts": "script.create",
                            "users": "user.create",
                            "actions": "action.create",
                        }[category]
                        emit("info", f"CREATE {category}/{name} via {method}.")
                        self.target_client.call(method, payload)
                        status = "created"
                        emit("success", f"Criado: {category}/{name}.")
                    else:
                        id_key = {
                            "roles": "roleid",
                            "usergroups": "usrgrpid",
                            "mediatypes": "mediatypeid",
                            "scripts": "scriptid",
                            "users": "userid",
                            "actions": "actionid",
                        }[category]
                        payload[id_key] = dst[id_key]
                        if str(payload[id_key]) != str(dst[id_key]):
                            raise UnresolvedReference(f"Proteção de identidade: {id_key} de UPDATE não corresponde ao objeto localizado no Zabbix 2.")
                        method = {
                            "roles": "role.update",
                            "usergroups": "usergroup.update",
                            "mediatypes": "mediatype.update",
                            "scripts": "script.update",
                            "users": "user.update",
                            "actions": "action.update",
                        }[category]
                        emit("info", f"UPDATE {category}/{name} via {method}.")
                        self.target_client.call(method, payload)
                        status = "updated"
                        emit("success", f"Atualizado: {category}/{name}.")
                    results.append({"category": category, "name": name, "status": status, "warnings": warnings})
                    for warning in warnings:
                        emit("warning", f"{category}/{name}: {warning}")
                except Exception as exc:
                    results.append({"category": category, "name": name, "status": "error", "message": str(exc)})
                    emit("error", f"Falha em {category}/{name}: {exc}")

            # Refresh target after each category so newly-created dependencies are resolvable by name.
            if category_names:
                emit("debug", f"Atualizando snapshot do destino após {category}...")
                target = Snapshot(self.target_client)

        summary = {
            "created": sum(1 for r in results if r["status"] == "created"),
            "updated": sum(1 for r in results if r["status"] == "updated"),
            "skipped": sum(1 for r in results if r["status"] == "skipped"),
            "errors": sum(1 for r in results if r["status"] == "error"),
        }
        emit("success" if summary["errors"] == 0 else "warning",
             f"Sync concluído: {summary['created']} criado(s), {summary['updated']} atualizado(s), {summary['skipped']} ignorado(s), {summary['errors']} erro(s).")
        return {
            "auto_added": auto_added,
            "results": results,
            "summary": summary,
        }

    @staticmethod
    def _redact(payload: Any) -> Any:
        data = copy.deepcopy(payload)
        secret_keys = {"passwd", "password", "token", "api_token", "privatekey"}
        def walk(v: Any) -> None:
            if isinstance(v, dict):
                for k in list(v):
                    if k.lower() in secret_keys and v[k]:
                        v[k] = "***"
                    else:
                        walk(v[k])
            elif isinstance(v, list):
                for x in v:
                    walk(x)
        walk(data)
        return data


    @staticmethod
    def _known_target_ids(target: Snapshot, attr: str) -> set[str]:
        value = getattr(target, attr, {})
        if isinstance(value, dict):
            return {str(v) for v in value.values() if str(v)}
        return set()

    @staticmethod
    def _assert_target_id(value: Any, allowed: set[str], path: str, *, allow_zero: bool = False) -> None:
        sid = str(value)
        if allow_zero and sid == "0":
            return
        if sid in allowed:
            return
        raise UnresolvedReference(
            f"Proteção de identidade bloqueou o payload: {path}='{sid}' não é um ID conhecido do Zabbix 2. "
            "IDs da origem nunca podem ser enviados diretamente ao destino."
        )

    def _validate_payload_target_ids(self, category: str, payload: dict[str, Any], target: Snapshot) -> None:
        """Defense-in-depth guard against cross-instance database IDs.

        Payload builders already resolve relations through logical identities. This
        second layer verifies that every relational ID that is about to be sent is
        either present in the target snapshot (or a planned synthetic ID during
        preview/preflight) or is an explicit Zabbix sentinel such as 0.
        """
        root_ids = {
            "roles": "roleid", "usergroups": "usrgrpid", "mediatypes": "mediatypeid",
            "scripts": "scriptid", "users": "userid", "actions": "actionid",
        }
        root_key = root_ids[category]
        if root_key in payload:
            raise UnresolvedReference(
                f"Proteção de identidade bloqueou o payload: {root_key} apareceu antes da etapa de UPDATE. "
                "O ID do objeto da origem não deve fazer parte do payload base."
            )

        # Database-local row IDs returned by action.get must never be sent back.
        forbidden_nested = {
            "operationid", "actionid", "opmessage_grpid", "opmessage_usrid",
            "opcommand_hstid", "opcommand_grpid", "opgroupid", "optemplateid",
            "optagid", "opconditionid", "conditionid",
        }
        def reject_forbidden(value: Any, path: str = "payload") -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    child_path = f"{path}.{key}"
                    if key in forbidden_nested:
                        raise UnresolvedReference(
                            f"Proteção de identidade bloqueou o payload: campo local '{child_path}' não pode ser enviado ao Zabbix 2."
                        )
                    reject_forbidden(child, child_path)
            elif isinstance(value, list):
                for idx, child in enumerate(value):
                    reject_forbidden(child, f"{path}[{idx}]")
        reject_forbidden(payload)

        # Fail closed for schema evolution: any ID-shaped field not explicitly
        # understood here must be reviewed before it can cross instances. `formulaid`
        # is intentionally exempt because Zabbix defines it as an arbitrary logical
        # identifier (A, B, C...) used inside custom action formulas, not a DB ID.
        known_relational_id_keys = {
            "roleid", "usrgrpid", "mediatypeid", "moduleid", "serviceid",
            "groupid", "userid", "scriptid", "hostid", "templateid", "id",
        }
        logical_non_db_ids = {"formulaid"}
        def reject_unknown_id_fields(value: Any, path: str = "payload") -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    child_path = f"{path}.{key}"
                    if key.lower().endswith("id") and key not in known_relational_id_keys and key not in logical_non_db_ids:
                        raise UnresolvedReference(
                            f"Proteção de identidade bloqueou o payload: campo ID não classificado '{child_path}'. "
                            "Revise o mapeamento por identidade lógica antes de permitir este campo."
                        )
                    reject_unknown_id_fields(child, child_path)
            elif isinstance(value, list):
                for idx, child in enumerate(value):
                    reject_unknown_id_fields(child, f"{path}[{idx}]")
        reject_unknown_id_fields(payload)

        # Also validate known relational ID keys wherever they appear. This is a
        # second net for future payload shapes: a known key may move to a new nested
        # object, but its value still must belong to the destination instance.
        service_ids_all = set(getattr(target, "service_id_name", {}).keys())
        for ids in getattr(target, "service_name_ids", {}).values():
            service_ids_all.update(str(v) for v in ids)
        relational_id_sets = {
            "roleid": self._known_target_ids(target, "role_name_id"),
            "usrgrpid": self._known_target_ids(target, "usrgrp_name_id"),
            "mediatypeid": self._known_target_ids(target, "mediatype_name_id"),
            "moduleid": {str(v) for v in getattr(target, "module_key_dbid", {}).values()},
            "serviceid": service_ids_all,
            "groupid": self._known_target_ids(target, "hostgroup_name_id"),
            "userid": self._known_target_ids(target, "user_name_id"),
            "scriptid": self._known_target_ids(target, "script_name_id"),
            "hostid": set(getattr(target, "host_id_name", {}).keys()),
            "templateid": set(getattr(target, "template_id_name", {}).keys()),
        }
        zero_sentinel_keys = {"usrgrpid", "mediatypeid", "groupid", "hostid"}
        def validate_known_ids_anywhere(value: Any, path: str = "payload") -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    child_path = f"{path}.{key}"
                    if key in relational_id_sets:
                        sid = str(child)
                        if not (sid == "0" and key in zero_sentinel_keys):
                            self._assert_target_id(sid, relational_id_sets[key], child_path)
                    validate_known_ids_anywhere(child, child_path)
            elif isinstance(value, list):
                for idx, child in enumerate(value):
                    validate_known_ids_anywhere(child, f"{path}[{idx}]")
        validate_known_ids_anywhere(payload)

        if category == "roles":
            module_ids = {str(v) for v in getattr(target, "module_key_dbid", {}).values()}
            service_ids = set(getattr(target, "service_id_name", {}).keys())
            for ids in getattr(target, "service_name_ids", {}).values():
                service_ids.update(str(v) for v in ids)
            rules = payload.get("rules") or {}
            for idx, item in enumerate(rules.get("modules", [])):
                self._assert_target_id(item.get("moduleid", ""), module_ids, f"rules.modules[{idx}].moduleid")
            for key in ("services.read.list", "services.write.list"):
                for idx, item in enumerate(rules.get(key, [])):
                    self._assert_target_id(item.get("serviceid", ""), service_ids, f"rules.{key}[{idx}].serviceid")
            return

        if category == "usergroups":
            hostgroup_ids = self._known_target_ids(target, "hostgroup_name_id")
            templategroup_ids = self._known_target_ids(target, "templategroup_name_id")
            for idx, item in enumerate(payload.get("hostgroup_rights", [])):
                self._assert_target_id(item.get("id", ""), hostgroup_ids, f"hostgroup_rights[{idx}].id")
            for idx, item in enumerate(payload.get("templategroup_rights", [])):
                self._assert_target_id(item.get("id", ""), templategroup_ids, f"templategroup_rights[{idx}].id")
            for idx, item in enumerate(payload.get("tag_filters", [])):
                self._assert_target_id(item.get("groupid", ""), hostgroup_ids, f"tag_filters[{idx}].groupid")
            return

        if category == "scripts":
            if "usrgrpid" in payload:
                self._assert_target_id(payload["usrgrpid"], self._known_target_ids(target, "usrgrp_name_id"), "usrgrpid", allow_zero=True)
            if "groupid" in payload:
                self._assert_target_id(payload["groupid"], self._known_target_ids(target, "hostgroup_name_id"), "groupid", allow_zero=True)
            return

        if category == "users":
            if "roleid" in payload:
                self._assert_target_id(payload["roleid"], self._known_target_ids(target, "role_name_id"), "roleid")
            usrgrp_ids = self._known_target_ids(target, "usrgrp_name_id")
            mediatype_ids = self._known_target_ids(target, "mediatype_name_id")
            for idx, item in enumerate(payload.get("usrgrps", [])):
                self._assert_target_id(item.get("usrgrpid", ""), usrgrp_ids, f"usrgrps[{idx}].usrgrpid")
            for idx, item in enumerate(payload.get("medias", [])):
                self._assert_target_id(item.get("mediatypeid", ""), mediatype_ids, f"medias[{idx}].mediatypeid")
            return

        if category == "actions":
            hostgroup_ids = self._known_target_ids(target, "hostgroup_name_id")
            host_ids = set(getattr(target, "host_id_name", {}).keys())
            trigger_ids = set(getattr(target, "trigger_id_key", {}).keys())
            template_ids = set(getattr(target, "template_id_name", {}).keys())
            service_ids = set(getattr(target, "service_id_name", {}).keys())
            for ids in getattr(target, "service_name_ids", {}).values():
                service_ids.update(str(v) for v in ids)
            usrgrp_ids = self._known_target_ids(target, "usrgrp_name_id")
            user_ids = self._known_target_ids(target, "user_name_id")
            mediatype_ids = self._known_target_ids(target, "mediatype_name_id")
            script_ids = self._known_target_ids(target, "script_name_id")

            for idx, cond in enumerate((payload.get("filter") or {}).get("conditions", [])):
                ctype = str(cond.get("conditiontype"))
                if ctype == "0":
                    self._assert_target_id(cond.get("value", ""), hostgroup_ids, f"filter.conditions[{idx}].value(hostgroup)")
                elif ctype == "1":
                    self._assert_target_id(cond.get("value", ""), host_ids, f"filter.conditions[{idx}].value(host)")
                elif ctype == "2":
                    self._assert_target_id(cond.get("value", ""), trigger_ids, f"filter.conditions[{idx}].value(trigger)")
                elif ctype == "13":
                    self._assert_target_id(cond.get("value", ""), template_ids, f"filter.conditions[{idx}].value(template)")
                elif ctype == "27":
                    self._assert_target_id(cond.get("value", ""), service_ids, f"filter.conditions[{idx}].value(service)")

            for bucket in ("operations", "recovery_operations", "update_operations"):
                for oi, op in enumerate(payload.get(bucket, [])):
                    prefix = f"{bucket}[{oi}]"
                    msg = op.get("opmessage")
                    msgs = msg if isinstance(msg, list) else ([msg] if isinstance(msg, dict) else [])
                    for mi, item in enumerate(msgs):
                        if "mediatypeid" in item:
                            self._assert_target_id(item["mediatypeid"], mediatype_ids, f"{prefix}.opmessage[{mi}].mediatypeid", allow_zero=True)
                    for idx, item in enumerate(op.get("opmessage_grp", [])):
                        self._assert_target_id(item.get("usrgrpid", ""), usrgrp_ids, f"{prefix}.opmessage_grp[{idx}].usrgrpid")
                    for idx, item in enumerate(op.get("opmessage_usr", [])):
                        self._assert_target_id(item.get("userid", ""), user_ids, f"{prefix}.opmessage_usr[{idx}].userid")
                    if op.get("opcommand") and "scriptid" in op["opcommand"]:
                        self._assert_target_id(op["opcommand"]["scriptid"], script_ids, f"{prefix}.opcommand.scriptid")
                    for idx, item in enumerate(op.get("opcommand_hst", [])):
                        self._assert_target_id(item.get("hostid", ""), host_ids, f"{prefix}.opcommand_hst[{idx}].hostid", allow_zero=True)
                    for collection in ("opcommand_grp", "opgroup"):
                        for idx, item in enumerate(op.get(collection, [])):
                            self._assert_target_id(item.get("groupid", ""), hostgroup_ids, f"{prefix}.{collection}[{idx}].groupid")
                    for idx, item in enumerate(op.get("optemplate", [])):
                        self._assert_target_id(item.get("templateid", ""), template_ids, f"{prefix}.optemplate[{idx}].templateid")
            return

        # Media types have no cross-object database IDs in the writable payload.
        if category == "mediatypes":
            return

    def _payload(
        self,
        category: str,
        src: dict[str, Any],
        source: Snapshot,
        target: Snapshot,
        temporary_password: str,
        creating: bool,
    ) -> tuple[dict[str, Any], list[str]]:
        warnings: list[str] = []

        if category == "roles":
            p: dict[str, Any] = {
                "name": src.get("name", ""),
                "type": src.get("type", "1"),
                "rules": copy.deepcopy(src.get("rules", {})),
            }
            rules = p.get("rules") or {}
            remapped_modules = []
            for module_rule in rules.get("modules", []):
                source_mid = str(module_rule.get("moduleid", ""))
                if not source_mid:
                    warnings.append("Referência vazia de módulo na Role foi ignorada; o Zabbix não aceita moduleid vazio em role.create/update.")
                    continue
                module_key = source.module_dbid_key.get(source_mid)
                if not module_key:
                    raise UnresolvedReference(
                        f"Módulo ID '{source_mid}' usado pela Role não pôde ser identificado no Zabbix 1."
                    )
                target_mid = target.module_key_dbid.get(module_key)
                if not target_mid:
                    raise UnresolvedReference(
                        f"Módulo de frontend '{module_key}' usado pela Role não existe no Zabbix 2. "
                        "Instale/habilite o mesmo módulo no destino antes de sincronizar a Role."
                    )
                remapped_modules.append({
                    "moduleid": target_mid,
                    "status": module_rule.get("status", "1"),
                })
            if "modules" in rules:
                rules["modules"] = remapped_modules

            for service_key in ("services.read.list", "services.write.list"):
                if service_key not in rules:
                    continue
                remapped_services = []
                for service_ref in rules.get(service_key, []):
                    source_sid = str(service_ref.get("serviceid", ""))
                    if not source_sid:
                        warnings.append(f"Referência vazia em {service_key} foi ignorada.")
                        continue
                    service_name = source.service_id_name.get(source_sid)
                    if not service_name:
                        raise UnresolvedReference(
                            f"Service ID '{source_sid}' usado pela Role não pôde ser identificado no Zabbix 1."
                        )
                    target_sid = target.ensure_service_id(service_name)
                    if not target_sid:
                        raise UnresolvedReference(
                            f"Service '{service_name}' usado pela Role não existe de forma única no Zabbix 2. "
                            "Crie/renomeie o mesmo Service no destino ou elimine nomes duplicados antes do sync."
                        )
                    remapped_services.append({"serviceid": target_sid})
                rules[service_key] = remapped_services

            p["rules"] = rules
            return p, warnings

        if category == "usergroups":
            p: dict[str, Any] = {
                "name": src["name"],
                "gui_access": src.get("gui_access", "0"),
                "users_status": src.get("users_status", "0"),
                "debug_mode": src.get("debug_mode", "0"),
            }
            if str(src.get("mfa_status", "0")) != "0":
                warnings.append("MFA do grupo não foi migrado porque MFA não faz parte do escopo.")
            if str(src.get("userdirectoryid", "0")) != "0":
                warnings.append("User directory/LDAP/SAML do grupo não foi migrado.")

            p["hostgroup_rights"] = []
            for r in src.get("hostgroup_rights", []):
                name = source.hostgroup_id_name.get(str(r.get("id")))
                if not name or name not in target.hostgroup_name_id:
                    raise UnresolvedReference(f"Host group '{name or r.get('id')}' usado nas permissões não existe no Zabbix 2.")
                p["hostgroup_rights"].append({"id": target.hostgroup_name_id[name], "permission": r.get("permission")})

            p["templategroup_rights"] = []
            for r in src.get("templategroup_rights", []):
                name = source.templategroup_id_name.get(str(r.get("id")))
                if not name or name not in target.templategroup_name_id:
                    raise UnresolvedReference(f"Template group '{name or r.get('id')}' usado nas permissões não existe no Zabbix 2.")
                p["templategroup_rights"].append({"id": target.templategroup_name_id[name], "permission": r.get("permission")})

            p["tag_filters"] = []
            for tf in src.get("tag_filters", []):
                name = source.hostgroup_id_name.get(str(tf.get("groupid")))
                if not name or name not in target.hostgroup_name_id:
                    raise UnresolvedReference(f"Host group '{name or tf.get('groupid')}' usado em tag filter não existe no Zabbix 2.")
                new_tf = copy.deepcopy(tf)
                new_tf["groupid"] = target.hostgroup_name_id[name]
                p["tag_filters"].append(new_tf)
            return p, warnings

        if category == "mediatypes":
            had_secret = bool(src.get("passwd")) and src.get("passwd") not in ("******", "********")
            p = _sanitize_mediatype(src, include_secret=True)
            if "passwd" not in p:
                warnings.append("Senha/segredo do media type não foi sobrescrito porque a API não o expõe de forma confiável.")
            elif had_secret:
                warnings.append("O media type retornou uma credencial pela API; ela será enviada ao destino e fica mascarada no preview.")
            return p, warnings

        if category == "scripts":
            p = _sanitize_script(src, include_secret=True)
            if "password" not in p and int(src.get("type", 0)) in (2, 3):
                warnings.append("Senha do script não foi sobrescrita; ajuste manualmente se o script usar credencial secreta.")
            gid = str(src.get("usrgrpid", "0"))
            if gid != "0":
                name = source.usrgrp_id_name.get(gid)
                if not name or name not in target.usrgrp_name_id:
                    raise UnresolvedReference(f"User group '{name or gid}' exigido pelo script não existe no Zabbix 2.")
                p["usrgrpid"] = target.usrgrp_name_id[name]
            hgid = str(src.get("groupid", "0"))
            if hgid != "0":
                name = source.hostgroup_id_name.get(hgid)
                if not name or name not in target.hostgroup_name_id:
                    raise UnresolvedReference(f"Host group '{name or hgid}' exigido pelo script não existe no Zabbix 2.")
                p["groupid"] = target.hostgroup_name_id[name]
            return p, warnings

        if category == "users":
            p = _select_fields(src, USER_WRITABLE_FIELDS)
            p.pop("roleid", None)
            if str(src.get("userdirectoryid", "0")) != "0" or str(src.get("provisioned", "0")) == "1":
                warnings.append("Usuário provisionado/diretório externo: o vínculo com LDAP/SAML/JIT não faz parte deste escopo; no destino ele será tratado como usuário local.")
            role_name = (src.get("role") or {}).get("name") or source.role_id_name.get(str(src.get("roleid", "")))
            if role_name:
                if role_name not in target.role_name_id:
                    raise UnresolvedReference(f"Role '{role_name}' não existe no Zabbix 2.")
                p["roleid"] = target.role_name_id[role_name]
            p["usrgrps"] = []
            for grp in src.get("usrgrps", []):
                name = grp.get("name")
                if name not in target.usrgrp_name_id:
                    raise UnresolvedReference(f"User group '{name}' não existe no Zabbix 2.")
                p["usrgrps"].append({"usrgrpid": target.usrgrp_name_id[name]})
            p["medias"] = []
            for media in src.get("medias", []):
                m = _select_fields(media, USER_MEDIA_WRITABLE_FIELDS)
                name = source.mediatype_id_name.get(str(m.get("mediatypeid", "")))
                if not name or name not in target.mediatype_name_id:
                    raise UnresolvedReference(f"Media type '{name or m.get('mediatypeid')}' usado pelo usuário não existe no Zabbix 2.")
                m["mediatypeid"] = target.mediatype_name_id[name]
                p["medias"].append(m)
            if creating:
                if not temporary_password:
                    raise UnresolvedReference("Usuário novo exige senha temporária no campo do portal.")
                p["passwd"] = temporary_password
                warnings.append("Senha temporária aplicada ao novo usuário; a senha original não é migrável pela API.")
            else:
                warnings.append("Senha do usuário existente no Zabbix 2 foi preservada.")
            return p, warnings

        if category == "actions":
            p = copy.deepcopy(src)
            p.pop("actionid", None)
            p.get("filter", {}).pop("eval_formula", None)
            for cond in p.get("filter", {}).get("conditions", []):
                cond.pop("conditionid", None)
                cond.pop("actionid", None)
                ctype = str(cond.get("conditiontype"))
                value = str(cond.get("value", ""))
                if ctype == "0":
                    cond["value"] = self._resolve_named(value, source.hostgroup_id_name, target.hostgroup_name_id, "host group")
                elif ctype == "1":
                    host_name = source.host_id_name.get(value)
                    if not host_name:
                        raise UnresolvedReference(f"Host ID {value} não pôde ser identificado no Zabbix 1.")
                    host_id = target.ensure_host_id(host_name)
                    if not host_id:
                        raise UnresolvedReference(f"host '{host_name}' não existe de forma única no Zabbix 2.")
                    cond["value"] = host_id
                elif ctype == "2":
                    key = source.trigger_id_key.get(value)
                    if not key:
                        raise UnresolvedReference(f"Trigger ID {value} não pôde ser identificado no Zabbix 1.")
                    ids = target.find_trigger_ids_by_key(key)
                    if len(ids) != 1:
                        raise UnresolvedReference(f"Trigger '{key}' tem {len(ids)} correspondências no Zabbix 2; esperado exatamente 1.")
                    cond["value"] = ids[0]
                elif ctype == "13":
                    template_name = source.template_id_name.get(value)
                    if not template_name:
                        raise UnresolvedReference(f"Template ID {value} não pôde ser identificado no Zabbix 1.")
                    template_id = target.ensure_template_id(template_name)
                    if not template_id:
                        raise UnresolvedReference(f"template '{template_name}' não existe de forma única no Zabbix 2.")
                    cond["value"] = template_id
                elif ctype == "27":
                    service_name = source.service_id_name.get(value)
                    if not service_name:
                        raise UnresolvedReference(f"Service ID {value} não pôde ser identificado no Zabbix 1.")
                    service_id = target.ensure_service_id(service_name)
                    if not service_id:
                        raise UnresolvedReference(f"Service '{service_name}' não existe de forma única no Zabbix 2.")
                    cond["value"] = service_id
            for bucket in ("operations", "recovery_operations", "update_operations"):
                for op in p.get(bucket, []):
                    op.pop("operationid", None)
                    op.pop("actionid", None)
                    self._map_operation_to_target(op, source, target)
            return p, warnings

        raise KeyError(category)

    @staticmethod
    def _resolve_named(source_id: str, source_id_name: dict[str, str], target_name_id: dict[str, str], label: str) -> str:
        name = source_id_name.get(source_id)
        if not name:
            raise UnresolvedReference(f"{label} ID {source_id} não foi localizado no Zabbix 1.")
        if name not in target_name_id:
            raise UnresolvedReference(f"{label} '{name}' não existe no Zabbix 2.")
        return target_name_id[name]

    def _map_operation_to_target(self, op: dict[str, Any], source: Snapshot, target: Snapshot) -> None:
        # Remove database-local IDs of action/link rows if a Zabbix release
        # happens to expose them in selectOperations=extend. Only logical
        # references are then remapped to IDs obtained from the target.
        nested_readonly_ids = {
            "opmessage_grpid", "opmessage_usrid", "opcommand_hstid",
            "opcommand_grpid", "opgroupid", "optemplateid", "optagid",
            "opconditionid", "conditionid", "operationid", "actionid",
        }
        def strip_nested_ids(value: Any) -> None:
            if isinstance(value, dict):
                for key in list(value):
                    if key in nested_readonly_ids:
                        value.pop(key, None)
                    else:
                        strip_nested_ids(value[key])
            elif isinstance(value, list):
                for child in value:
                    strip_nested_ids(child)
        strip_nested_ids(op)

        msg = op.get("opmessage")
        msgs = msg if isinstance(msg, list) else ([msg] if isinstance(msg, dict) else [])
        for m in msgs:
            mtid = str(m.get("mediatypeid", "0"))
            if mtid != "0":
                m["mediatypeid"] = self._resolve_named(mtid, source.mediatype_id_name, target.mediatype_name_id, "media type")
        for ent in op.get("opmessage_grp", []):
            iid = str(ent.get("usrgrpid", ""))
            ent["usrgrpid"] = self._resolve_named(iid, source.usrgrp_id_name, target.usrgrp_name_id, "user group")
        for ent in op.get("opmessage_usr", []):
            iid = str(ent.get("userid", ""))
            ent["userid"] = self._resolve_named(iid, source.user_id_name, target.user_name_id, "usuário")
        if op.get("opcommand"):
            sid = str(op["opcommand"].get("scriptid", ""))
            op["opcommand"]["scriptid"] = self._resolve_named(sid, source.script_id_name, target.script_name_id, "script")
        for ent in op.get("opcommand_hst", []):
            hid = str(ent.get("hostid", ""))
            if hid == "0":
                # Zabbix sentinel: execute on the current host. This is not a
                # database ID and must remain 0.
                ent["hostid"] = "0"
                continue
            host_name = source.host_id_name.get(hid)
            if not host_name:
                raise UnresolvedReference(f"host ID {hid} não foi localizado no Zabbix 1.")
            target_id = target.ensure_host_id(host_name)
            if not target_id:
                raise UnresolvedReference(f"host '{host_name}' não existe de forma única no Zabbix 2.")
            ent["hostid"] = target_id
        for ent in op.get("opcommand_grp", []):
            gid = str(ent.get("groupid", ""))
            ent["groupid"] = self._resolve_named(gid, source.hostgroup_id_name, target.hostgroup_name_id, "host group")
        for ent in op.get("opgroup", []):
            gid = str(ent.get("groupid", ""))
            ent["groupid"] = self._resolve_named(gid, source.hostgroup_id_name, target.hostgroup_name_id, "host group")
        for ent in op.get("optemplate", []):
            tid = str(ent.get("templateid", ""))
            template_name = source.template_id_name.get(tid)
            if not template_name:
                raise UnresolvedReference(f"template ID {tid} não foi localizado no Zabbix 1.")
            target_id = target.ensure_template_id(template_name)
            if not target_id:
                raise UnresolvedReference(f"template '{template_name}' não existe de forma única no Zabbix 2.")
            ent["templateid"] = target_id
