from __future__ import annotations

import copy
import math
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .models import ComparisonFrontModel
from .zabbix_client import ZabbixClient


RUNTIME_ITEM_FIELDS = {"itemid", "hostid", "state", "error", "lastclock", "lastns", "lastvalue", "flags"}
RUNTIME_TRIGGER_FIELDS = {"triggerid", "state", "error", "value", "flags"}
RUNTIME_LLD_FIELDS = {"itemid", "hostid", "state", "error"}

ITEM_CONFIG_FIELDS = (
    "name", "key_", "type", "value_type", "status", "delay", "history", "trends", "units",
    "description", "params", "timeout", "url", "query_fields", "posts", "status_codes",
    "follow_redirects", "post_type", "http_proxy", "retrieve_mode", "request_method",
    "output_format", "verify_peer", "verify_host", "allow_traps", "trapper_hosts",
    "logtimefmt", "jmx_endpoint", "snmp_oid", "ipmi_sensor", "authtype", "username",
    "inventory_link", "parameters"
)
TRIGGER_CONFIG_FIELDS = (
    "description", "expression", "recovery_expression", "priority", "status", "type",
    "manual_close", "event_name", "opdata", "comments", "correlation_mode", "correlation_tag",
)
LLD_CONFIG_FIELDS = (
    "name", "key_", "type", "status", "delay", "lifetime", "lifetime_type",
    "enabled_lifetime", "enabled_lifetime_type", "description", "params", "timeout", "url",
    "query_fields", "posts", "status_codes", "follow_redirects", "post_type", "http_proxy",
    "retrieve_mode", "request_method", "output_format", "verify_peer", "verify_host",
    "allow_traps", "trapper_hosts", "jmx_endpoint", "snmp_oid", "ipmi_sensor", "authtype",
    "username", "parameters",
)


def _deep_sort(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _deep_sort(value[k]) for k in sorted(value)}
    if isinstance(value, list):
        vals = [_deep_sort(v) for v in value]
        try:
            return sorted(vals, key=lambda x: repr(x))
        except Exception:
            return vals
    return value


def _clean_secretish(value: Any) -> Any:
    """Redact obvious secret-bearing fields before returning configs to the UI."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            lk = k.lower()
            if lk in {"password", "passwd", "ssl_key_password", "privatekey"}:
                out[k] = "<redacted>" if v else ""
            elif lk == "headers" and isinstance(v, list):
                hdrs = []
                for h in v:
                    if isinstance(h, dict) and str(h.get("name", "")).lower() in {"authorization", "x-api-key", "api-key"}:
                        hdrs.append({"name": h.get("name"), "value": "<redacted>"})
                    else:
                        hdrs.append(_clean_secretish(h))
                out[k] = hdrs
            else:
                out[k] = _clean_secretish(v)
        return out
    if isinstance(value, list):
        return [_clean_secretish(v) for v in value]
    return value


def _selected(d: dict[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    return {k: copy.deepcopy(d.get(k)) for k in fields if k in d}


def _diff(src: Any, dst: Any) -> list[dict[str, Any]]:
    if isinstance(src, dict) and isinstance(dst, dict):
        rows: list[dict[str, Any]] = []
        for key in sorted(set(src) | set(dst)):
            if _deep_sort(src.get(key)) != _deep_sort(dst.get(key)):
                rows.append({"field": key, "source": src.get(key), "target": dst.get(key)})
        return rows
    if _deep_sort(src) != _deep_sort(dst):
        return [{"field": "value", "source": src, "target": dst}]
    return []


def _base_row(key: str, name: str, host: str | None, src: Any, dst: Any) -> dict[str, Any]:
    if src is None:
        status = "extra"
        differences: list[dict[str, Any]] = []
    elif dst is None:
        status = "missing"
        differences = []
    else:
        differences = _diff(src, dst)
        status = "different" if differences else "equal"
    return {
        "key": key,
        "name": name,
        "host": host,
        "status": status,
        "source": src,
        "target": dst,
        "differences": differences,
        "notes": [],
    }


def _counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    out = {"total": len(rows), "equal": 0, "different": 0, "missing": 0, "extra": 0, "warning": 0}
    for row in rows:
        status = row.get("status")
        if status in out:
            out[status] += 1
        if row.get("warning"):
            out["warning"] += 1
    return out


def _host_name(obj: dict[str, Any]) -> str:
    hosts = obj.get("hosts") or []
    if hosts:
        return str(hosts[0].get("host") or hosts[0].get("name") or "")
    return str(obj.get("host") or "")


def _trigger_owner_key(obj: dict[str, Any]) -> str:
    hosts = sorted(str(h.get("host") or h.get("name") or "") for h in obj.get("hosts", []))
    return f"{'|'.join(hosts)}::{obj.get('description', '')}"


def _interface_type_name(value: Any) -> str:
    return {1: "Agent", 2: "SNMP", 3: "IPMI", 4: "JMX"}.get(int(value or 0), str(value or "?"))


def _numeric_equal(a: Any, b: Any, tolerance: float) -> bool:
    if str(a) == str(b):
        return True
    try:
        fa = float(a)
        fb = float(b)
        if not (math.isfinite(fa) and math.isfinite(fb)):
            return False
        return abs(fa - fb) <= tolerance
    except Exception:
        return False


@dataclass
class ScopedSnapshot:
    client: ZabbixClient
    group_names: list[str]
    enabled_hosts_only: bool
    section: str = "all"
    batch_size: int = 100
    log: Callable[[str], None] | None = None

    def _log(self, message: str) -> None:
        if self.log:
            name = getattr(getattr(self.client, "conn", None), "name", "Zabbix")
            self.log(f"{name}: {message}")

    @staticmethod
    def _chunks(values: list[str], size: int) -> Iterable[list[str]]:
        size = max(1, int(size or 1))
        for idx in range(0, len(values), size):
            yield values[idx:idx + size]

    def _call_by_ids(
        self,
        method: str,
        id_field: str,
        ids: Iterable[str],
        params: dict[str, Any],
        label: str | None = None,
    ) -> list[dict[str, Any]]:
        values = sorted({str(x) for x in ids if str(x) not in {"", "0", "None"}})
        if not values:
            return []
        chunks = list(self._chunks(values, self.batch_size))
        out: list[dict[str, Any]] = []
        for idx, chunk in enumerate(chunks, start=1):
            payload = copy.deepcopy(params)
            payload[id_field] = chunk
            self._log(f"{label or method}: lote {idx}/{len(chunks)} ({len(chunk)} IDs)")
            rows = self.client.call(method, payload)
            if isinstance(rows, list):
                out.extend(rows)
                self._log(f"{label or method}: lote {idx}/{len(chunks)} retornou {len(rows)} registro(s)")
        return out

    def _call_by_hosts(self, method: str, params: dict[str, Any], label: str | None = None) -> list[dict[str, Any]]:
        return self._call_by_ids(method, "hostids", self.hostids, params, label)

    def __post_init__(self) -> None:
        # Always initialize every attribute used by comparison handlers.  Large
        # environments load only the data required by the selected section.
        self.warnings: list[str] = []
        self.templates: list[dict[str, Any]] = []
        self.template_by_name: dict[str, dict[str, Any]] = {}
        self.template_by_id: dict[str, dict[str, Any]] = {}
        self.template_reference_name_by_id: dict[str, str] = {}
        self.items: list[dict[str, Any]] = []
        self.item_by_id: dict[str, dict[str, Any]] = {}
        self.item_lineage_by_id: dict[str, dict[str, Any]] = {}
        self.triggers: list[dict[str, Any]] = []
        self.trigger_by_id: dict[str, dict[str, Any]] = {}
        self.trigger_lineage_by_id: dict[str, dict[str, Any]] = {}
        self.discoveries: list[dict[str, Any]] = []
        self.discovery_by_id: dict[str, dict[str, Any]] = {}
        self.item_prototypes: list[dict[str, Any]] = []
        self.trigger_prototypes: list[dict[str, Any]] = []

        self.version = self.client.version()
        self._log(f"API {self.version}; preparando seção {self.section}")
        all_groups = self.client.call("hostgroup.get", {"output": ["groupid", "name"]})
        group_by_name = {str(g["name"]): str(g["groupid"]) for g in all_groups}
        missing_groups = [g for g in self.group_names if g not in group_by_name]
        if missing_groups:
            self.warnings.append("Grupos não encontrados: " + ", ".join(sorted(missing_groups)))
        self.groupids = [group_by_name[g] for g in self.group_names if g in group_by_name]

        if not self.groupids:
            self.hosts = []
        else:
            host_params: dict[str, Any] = {
                "output": ["hostid", "host", "name", "status", "description", "inventory_mode"],
                "groupids": self.groupids,
            }
            if self.section in {"hosts", "all"}:
                host_params["selectHostGroups"] = ["groupid", "name"]
                host_params["selectInterfaces"] = "extend"
                host_params["selectParentTemplates"] = ["templateid", "host", "name", "link_type"]
            elif self.section == "templates":
                host_params["selectParentTemplates"] = ["templateid", "host", "name", "link_type"]
            elif self.section == "interfaces":
                host_params["selectInterfaces"] = "extend"
            elif self.section == "macros":
                host_params["selectMacros"] = "extend"
            elif self.section == "tags":
                host_params["selectTags"] = "extend"
                host_params["selectInheritedTags"] = ["tag", "value"]
            if self.enabled_hosts_only:
                host_params["filter"] = {"status": "0"}
            self._log(f"host.get: grupos={len(self.groupids)}")
            self.hosts = self.client.call("host.get", host_params)
            self._log(f"host.get: {len(self.hosts)} host(s) no escopo")

        self.hostids = sorted({str(h["hostid"]) for h in self.hosts})
        self.host_by_id = {str(h["hostid"]): h for h in self.hosts}
        self.host_by_name = {str(h["host"]): h for h in self.hosts}
        if not self.hostids:
            return

        # Templates are expensive and are therefore loaded only in the Templates
        # view.  The closure starts at direct host links and recursively follows
        # parent templates, never scanning unrelated templates in the Zabbix.
        if self.section in {"templates", "all"}:
            pending_templateids = {
                str(t.get("templateid"))
                for h in self.hosts
                for t in h.get("parentTemplates", [])
                if t.get("templateid")
            }
            seen_templateids: set[str] = set()
            templates: list[dict[str, Any]] = []
            while pending_templateids:
                batch_ids = sorted(pending_templateids - seen_templateids)
                if not batch_ids:
                    break
                rows = self._call_by_ids(
                    "template.get", "templateids", batch_ids,
                    {
                        "output": ["templateid", "host", "name", "description", "status"],
                        "selectParentTemplates": ["templateid", "host", "name"],
                        "selectTemplateGroups": ["groupid", "name"],
                        "selectTags": "extend",
                        "selectMacros": "extend",
                    },
                    "template.get",
                )
                seen_templateids.update(batch_ids)
                templates.extend(rows)
                for row in rows:
                    for parent in row.get("parentTemplates", []):
                        pid = str(parent.get("templateid") or "")
                        if pid and pid not in seen_templateids:
                            pending_templateids.add(pid)
            self.templates = templates
            self.template_by_name = {str(t.get("host") or t.get("name") or ""): t for t in templates}
            self.template_by_id = {str(t.get("templateid")): t for t in templates if t.get("templateid")}
            self.template_reference_name_by_id = {
                tid: str(t.get("host") or t.get("name") or tid)
                for tid, t in self.template_by_id.items()
            }
            self._log(f"Templates no escopo recursivo: {len(self.templates)}")

        # Items: tailor fields/selects to the section.  This is the largest data
        # set in most environments, so every call is chunked by hostids.
        if self.section in {"items", "tags", "data", "unsupported", "lld_health", "all"}:
            if self.section in {"items", "all"}:
                item_params: dict[str, Any] = {
                    "output": list(dict.fromkeys(["itemid", "hostid", "templateid", *ITEM_CONFIG_FIELDS, "master_itemid", "interfaceid", "valuemapid"])),
                    "selectHosts": ["hostid", "host", "name"],
                    "selectInterfaces": ["interfaceid", "type", "main", "useip", "ip", "dns", "port"],
                    "selectPreprocessing": "extend",
                    "selectValueMap": ["valuemapid", "name"],
                }
            elif self.section == "tags":
                item_params = {
                    "output": ["itemid", "hostid", "name", "key_"],
                    "selectHosts": ["hostid", "host", "name"],
                    "selectTags": "extend",
                }
            elif self.section == "data":
                item_params = {
                    "output": ["itemid", "hostid", "name", "key_", "status", "value_type", "state", "error", "lastclock", "lastvalue"],
                    "selectHosts": ["hostid", "host", "name"],
                }
            elif self.section == "unsupported":
                item_params = {
                    "output": ["itemid", "hostid", "name", "key_", "state", "error"],
                    "selectHosts": ["hostid", "host", "name"],
                }
            else:  # lld_health
                item_params = {
                    "output": ["itemid", "hostid", "name", "key_"],
                    "selectHosts": ["hostid", "host", "name"],
                }
            self.items = self._call_by_hosts("item.get", item_params, "item.get")
            self.item_by_id = {str(i["itemid"]): i for i in self.items if i.get("itemid")}
            self.item_lineage_by_id = dict(self.item_by_id)
            self._log(f"Itens carregados para {self.section}: {len(self.items)}")

        if self.section in {"items", "all"}:
            pending_itemids = {
                str(i.get("templateid")) for i in self.items
                if str(i.get("templateid") or "0") not in {"", "0"}
            }
            seen_itemids = set(self.item_lineage_by_id)
            while pending_itemids:
                batch_ids = sorted(pending_itemids - seen_itemids)
                if not batch_ids:
                    break
                rows = self._call_by_ids(
                    "item.get", "itemids", batch_ids,
                    {
                        "output": ["itemid", "hostid", "templateid", "name", "key_"],
                        "selectHosts": ["hostid", "host", "name"],
                    },
                    "item.get linhagem",
                )
                seen_itemids.update(batch_ids)
                for row in rows:
                    rid = str(row.get("itemid") or "")
                    if rid:
                        self.item_lineage_by_id[rid] = row
                    parent_id = str(row.get("templateid") or "0")
                    if parent_id not in {"", "0"} and parent_id not in seen_itemids:
                        pending_itemids.add(parent_id)

        # Triggers are also loaded in chunks, with full details only when the
        # Trigger view requires them.
        if self.section in {"triggers", "tags", "unsupported", "events", "problems", "all"}:
            if self.section in {"triggers", "all"}:
                trigger_params: dict[str, Any] = {
                    "output": list(dict.fromkeys(["triggerid", "templateid", *TRIGGER_CONFIG_FIELDS])),
                    "selectHosts": ["hostid", "host", "name"],
                    "selectTags": "extend",
                    "selectDependencies": ["triggerid", "description"],
                }
            elif self.section == "tags":
                trigger_params = {
                    "output": ["triggerid", "description"],
                    "selectHosts": ["hostid", "host", "name"],
                    "selectTags": "extend",
                }
            elif self.section == "unsupported":
                trigger_params = {
                    "output": ["triggerid", "description", "state", "error"],
                    "selectHosts": ["hostid", "host", "name"],
                }
            else:  # events/problems need objectid -> logical trigger identity
                trigger_params = {
                    "output": ["triggerid", "description", "expression"],
                    "selectHosts": ["hostid", "host", "name"],
                }
            self.triggers = self._call_by_hosts("trigger.get", trigger_params, "trigger.get")
            self.trigger_by_id = {str(t["triggerid"]): t for t in self.triggers if t.get("triggerid")}
            self.trigger_lineage_by_id = dict(self.trigger_by_id)
            self._log(f"Triggers carregadas para {self.section}: {len(self.triggers)}")

        if self.section in {"triggers", "all"}:
            pending_triggerids = {
                str(t.get("templateid")) for t in self.triggers
                if str(t.get("templateid") or "0") not in {"", "0"}
            }
            seen_triggerids = set(self.trigger_lineage_by_id)
            while pending_triggerids:
                batch_ids = sorted(pending_triggerids - seen_triggerids)
                if not batch_ids:
                    break
                rows = self._call_by_ids(
                    "trigger.get", "triggerids", batch_ids,
                    {
                        "output": ["triggerid", "templateid", "description", "expression"],
                        "selectHosts": ["hostid", "host", "name"],
                    },
                    "trigger.get linhagem",
                )
                seen_triggerids.update(batch_ids)
                for row in rows:
                    rid = str(row.get("triggerid") or "")
                    if rid:
                        self.trigger_lineage_by_id[rid] = row
                        self.trigger_by_id.setdefault(rid, row)
                    parent_id = str(row.get("templateid") or "0")
                    if parent_id not in {"", "0"} and parent_id not in seen_triggerids:
                        pending_triggerids.add(parent_id)

            dependency_ids = {
                str(dep.get("triggerid"))
                for trig in self.triggers
                for dep in trig.get("dependencies", [])
                if dep.get("triggerid") and str(dep.get("triggerid")) not in self.trigger_by_id
            }
            if dependency_ids:
                dependency_triggers = self._call_by_ids(
                    "trigger.get", "triggerids", dependency_ids,
                    {
                        "output": ["triggerid", "description", "expression"],
                        "selectHosts": ["hostid", "host", "name"],
                    },
                    "trigger.get dependências",
                )
                for dep in dependency_triggers:
                    self.trigger_by_id[str(dep["triggerid"])] = dep

        # LLD configuration/health.  Full nested data is requested only for the
        # Discoveries view; health/unsupported use narrow outputs.
        if self.section in {"discoveries", "unsupported", "lld_health", "all"}:
            if self.section in {"discoveries", "all"}:
                lld_params: dict[str, Any] = {
                    "output": list(dict.fromkeys(["itemid", "hostid", "templateid", *LLD_CONFIG_FIELDS, "master_itemid", "interfaceid"])),
                    "selectHosts": ["hostid", "host", "name"],
                    "selectFilter": "extend",
                    "selectPreprocessing": "extend",
                    "selectLLDMacroPaths": "extend",
                    "selectOverrides": "extend",
                }
            else:
                lld_params = {
                    "output": ["itemid", "hostid", "name", "key_", "status", "state", "error"],
                    "selectHosts": ["hostid", "host", "name"],
                }
            self.discoveries = self._call_by_hosts("discoveryrule.get", lld_params, "discoveryrule.get")
            self.discovery_by_id = {str(d["itemid"]): d for d in self.discoveries if d.get("itemid")}
            self._log(f"LLDs carregadas para {self.section}: {len(self.discoveries)}")

        if self.section in {"discoveries", "all"}:
            # Resolve master items without loading every normal item.
            master_ids = {
                str(rule.get("master_itemid")) for rule in self.discoveries
                if str(rule.get("master_itemid") or "0") not in {"", "0"}
            }
            missing_master_ids = master_ids - set(self.item_by_id)
            if missing_master_ids:
                refs = self._call_by_ids(
                    "item.get", "itemids", missing_master_ids,
                    {
                        "output": ["itemid", "hostid", "name", "key_"],
                        "selectHosts": ["hostid", "host", "name"],
                    },
                    "item.get master LLD",
                )
                for ref in refs:
                    self.item_by_id[str(ref["itemid"])] = ref

            override_templateids: set[str] = set()

            def collect_templateids(value: Any) -> None:
                if isinstance(value, dict):
                    for k, v in value.items():
                        if k == "templateid" and str(v or "0") not in {"", "0"}:
                            override_templateids.add(str(v))
                        else:
                            collect_templateids(v)
                elif isinstance(value, list):
                    for v in value:
                        collect_templateids(v)

            for rule in self.discoveries:
                collect_templateids(rule.get("overrides", []))
            missing_override_templateids = sorted(override_templateids - set(self.template_reference_name_by_id))
            if missing_override_templateids:
                refs = self._call_by_ids(
                    "template.get", "templateids", missing_override_templateids,
                    {"output": ["templateid", "host", "name"]},
                    "template.get refs LLD",
                )
                for ref in refs:
                    tid = str(ref.get("templateid") or "")
                    if tid:
                        self.template_reference_name_by_id[tid] = str(ref.get("host") or ref.get("name") or tid)

        if self.section in {"lld_health", "all"}:
            self.item_prototypes = self._call_by_hosts(
                "itemprototype.get",
                {
                    "output": ["itemid", "hostid", "name", "key_", "status", "type", "value_type"],
                    "selectHosts": ["hostid", "host", "name"],
                    "selectDiscoveryRule": ["itemid", "key_", "name"],
                },
                "itemprototype.get",
            )
            self.trigger_prototypes = self._call_by_hosts(
                "triggerprototype.get",
                {
                    "output": ["triggerid", "description", "expression", "status", "priority"],
                    "selectHosts": ["hostid", "host", "name"],
                    "selectDiscoveryRule": ["itemid", "key_", "name"],
                },
                "triggerprototype.get",
            )
    def item_key_by_id(self, itemid: Any) -> str:
        item = self.item_by_id.get(str(itemid)) if hasattr(self, "item_by_id") else None
        if not item:
            return ""
        return f"{_host_name(item)}::{item.get('key_', '')}"

    def trigger_key_by_id(self, triggerid: Any) -> str:
        trig = self.trigger_by_id.get(str(triggerid)) if hasattr(self, "trigger_by_id") else None
        return _trigger_owner_key(trig) if trig else f"triggerid:{triggerid}"

    def discovery_key_by_id(self, itemid: Any) -> str:
        d = self.discovery_by_id.get(str(itemid)) if hasattr(self, "discovery_by_id") else None
        return f"{_host_name(d)}::{d.get('key_', '')}" if d else f"lldid:{itemid}"

    def item_root_template(self, item: dict[str, Any] | None) -> str:
        """Return the root/original template technical name for an inherited item.

        Direct host items return an empty string.  The chain is walked using
        item.templateid, which is the parent template item ID in Zabbix 7.0.
        """
        if not item:
            return ""
        parent_id = str(item.get("templateid") or "0")
        if parent_id in {"", "0"}:
            return ""
        current = item
        visited: set[str] = set()
        while True:
            parent_id = str(current.get("templateid") or "0")
            if parent_id in {"", "0"}:
                owner = _host_name(current)
                return owner if owner and owner not in self.host_by_name else ""
            if parent_id in visited:
                return "<ciclo-de-template>"
            visited.add(parent_id)
            parent = self.item_lineage_by_id.get(parent_id)
            if not parent:
                return "<template-raiz-nao-resolvido>"
            current = parent

    def trigger_root_template(self, trigger: dict[str, Any] | None) -> str:
        """Return the root/original template(s) for an inherited trigger."""
        if not trigger:
            return ""
        parent_id = str(trigger.get("templateid") or "0")
        if parent_id in {"", "0"}:
            return ""
        current = trigger
        visited: set[str] = set()
        while True:
            parent_id = str(current.get("templateid") or "0")
            if parent_id in {"", "0"}:
                owners = sorted({
                    str(h.get("host") or h.get("name") or "")
                    for h in current.get("hosts", [])
                    if str(h.get("host") or h.get("name") or "")
                })
                owners = [x for x in owners if x not in self.host_by_name]
                return " | ".join(owners)
            if parent_id in visited:
                return "<ciclo-de-template>"
            visited.add(parent_id)
            parent = self.trigger_lineage_by_id.get(parent_id)
            if not parent:
                return "<template-raiz-nao-resolvido>"
            current = parent

    def normalize_lld_nested(self, value: Any) -> Any:
        """Normalize nested LLD filter/path/override objects without Zabbix IDs."""
        if isinstance(value, list):
            return [self.normalize_lld_nested(v) for v in value]
        if not isinstance(value, dict):
            return value

        # Filter formula IDs are logical placeholders, but the API may generate
        # them anew. Canonicalize them so equivalent custom formulas do not
        # become false differences merely because one side uses A/B and the
        # other X/Y. For non-custom filters formula IDs are not semantically
        # relevant and are omitted altogether.
        if isinstance(value.get("conditions"), list) and "evaltype" in value:
            evaltype = str(value.get("evaltype", "0"))
            prepared: list[tuple[str, dict[str, Any], str]] = []
            for condition in value.get("conditions", []):
                if not isinstance(condition, dict):
                    continue
                old_formulaid = str(condition.get("formulaid") or "")
                clean_condition = {
                    k: self.normalize_lld_nested(v)
                    for k, v in condition.items()
                    if k != "formulaid" and not (k.lower().endswith("id") and k != "formulaid")
                }
                prepared.append((repr(_deep_sort(clean_condition)), clean_condition, old_formulaid))
            prepared.sort(key=lambda x: x[0])
            id_map: dict[str, str] = {}
            normalized_conditions: list[dict[str, Any]] = []
            for idx, (_, condition, old_formulaid) in enumerate(prepared, start=1):
                c = dict(condition)
                if evaltype == "3":
                    canonical = f"C{idx}"
                    if old_formulaid:
                        id_map[old_formulaid] = canonical
                    c["formulaid"] = canonical
                normalized_conditions.append(c)

            out_filter: dict[str, Any] = {}
            for key, raw in value.items():
                if key in {"conditions", "eval_formula"}:
                    continue
                if key == "formula" and evaltype == "3":
                    formula = str(raw or "")
                    for old in sorted(id_map, key=len, reverse=True):
                        formula = re.sub(rf"(?<![A-Z0-9_]){re.escape(old)}(?![A-Z0-9_])", id_map[old], formula)
                    out_filter[key] = formula
                    continue
                if key.lower().endswith("id") and key != "formulaid":
                    continue
                out_filter[key] = self.normalize_lld_nested(raw)
            out_filter["conditions"] = normalized_conditions
            return out_filter

        out: dict[str, Any] = {}
        for key, raw in value.items():
            # formulaid (A/B/C...) is semantic and must be preserved. Other
            # object IDs are environment-local and must not affect comparison.
            if key == "templateid":
                tid = str(raw or "")
                out["template"] = self.template_reference_name_by_id.get(tid, "<template-nao-resolvido>")
                continue
            if key.lower().endswith("id") and key != "formulaid":
                continue
            out[key] = self.normalize_lld_nested(raw)
        return out


class ComparisonEngine:
    def __init__(self, source: ZabbixClient, target: ZabbixClient):
        self.source = source
        self.target = target

    def snapshot_pair(
        self,
        front: ComparisonFrontModel,
        section: str = "all",
        batch_size: int = 100,
        log: Callable[[str], None] | None = None,
    ) -> tuple[ScopedSnapshot, ScopedSnapshot]:
        if log:
            log(f"Iniciando Zabbix 1 / seção {section}")
        src = ScopedSnapshot(self.source, front.source_groups, front.source_enabled_hosts_only, section=section, batch_size=batch_size, log=log)
        # Target is deliberately not filtered by status. A disabled target host
        # with the same technical name is a meaningful divergence.
        if log:
            log(f"Iniciando Zabbix 2 / seção {section}")
        dst = ScopedSnapshot(self.target, front.target_groups, False, section=section, batch_size=batch_size, log=log)
        return src, dst

    @staticmethod
    def _host_config(h: dict[str, Any]) -> dict[str, Any]:
        interfaces = []
        for i in h.get("interfaces", []):
            interfaces.append({
                "type": str(i.get("type", "")),
                "main": str(i.get("main", "")),
                "useip": str(i.get("useip", "")),
                "ip": i.get("ip", ""),
                "dns": i.get("dns", ""),
                "port": i.get("port", ""),
                "details": _clean_secretish(i.get("details", {})),
            })
        return _deep_sort({
            "technical_name": h.get("host"),
            "visible_name": h.get("name"),
            "status": h.get("status"),
            "description": h.get("description", ""),
            "inventory_mode": h.get("inventory_mode"),
            "groups": sorted(g.get("name", "") for g in h.get("hostgroups", [])),
            "templates": sorted(t.get("host") or t.get("name", "") for t in h.get("parentTemplates", [])),
            "interfaces": interfaces,
        })

    @staticmethod
    def _item_config(snap: ScopedSnapshot, item: dict[str, Any]) -> dict[str, Any]:
        cfg = _selected(item, ITEM_CONFIG_FIELDS)
        cfg["root_template"] = snap.item_root_template(item)
        cfg["preprocessing"] = item.get("preprocessing", [])
        cfg["master_item"] = snap.item_key_by_id(item.get("master_itemid")) if str(item.get("master_itemid", "0")) not in {"", "0"} else ""
        ints = item.get("interfaces") or []
        if ints:
            i = ints[0]
            cfg["interface"] = {
                "type": str(i.get("type", "")), "main": str(i.get("main", "")), "useip": str(i.get("useip", "")),
                "ip": i.get("ip", ""), "dns": i.get("dns", ""), "port": i.get("port", ""),
            }
        vm = item.get("valuemap") or []
        if isinstance(vm, list) and vm:
            cfg["valuemap"] = vm[0].get("name", "")
        elif isinstance(vm, dict):
            cfg["valuemap"] = vm.get("name", "")
        return _deep_sort(_clean_secretish(cfg))

    @staticmethod
    def _trigger_config(trig: dict[str, Any], snap: ScopedSnapshot) -> dict[str, Any]:
        cfg = _selected(trig, TRIGGER_CONFIG_FIELDS)
        cfg["root_template"] = snap.trigger_root_template(trig)
        cfg["tags"] = sorted(
            [{"tag": t.get("tag", ""), "value": t.get("value", "")} for t in trig.get("tags", [])],
            key=lambda x: (x["tag"], x["value"]),
        )
        deps = []
        for d in trig.get("dependencies", []):
            deps.append(snap.trigger_key_by_id(d.get("triggerid")))
        cfg["dependencies"] = sorted(deps)
        return _deep_sort(cfg)

    @staticmethod
    def _lld_config(snap: ScopedSnapshot, rule: dict[str, Any]) -> dict[str, Any]:
        cfg = _selected(rule, LLD_CONFIG_FIELDS)
        cfg["filter"] = snap.normalize_lld_nested(rule.get("filter", {}))
        cfg["preprocessing"] = rule.get("preprocessing", [])
        cfg["lld_macro_paths"] = snap.normalize_lld_nested(rule.get("lld_macro_paths", []))
        cfg["overrides"] = snap.normalize_lld_nested(_clean_secretish(rule.get("overrides", [])))
        cfg["master_item"] = snap.item_key_by_id(rule.get("master_itemid")) if str(rule.get("master_itemid", "0")) not in {"", "0"} else ""
        return _deep_sort(_clean_secretish(cfg))

    @staticmethod
    def _template_config(template: dict[str, Any]) -> dict[str, Any]:
        macros = []
        for m in template.get("macros", []):
            mtype = str(m.get("type", "0"))
            macros.append({
                "macro": m.get("macro", ""),
                "type": mtype,
                "value": "<secret-not-comparable>" if mtype == "1" else m.get("value", ""),
                "description": m.get("description", ""),
            })
        return _deep_sort({
            "technical_name": template.get("host"),
            "visible_name": template.get("name"),
            "description": template.get("description", ""),
            "groups": sorted(g.get("name", "") for g in template.get("templategroups", [])),
            "parent_templates": sorted(t.get("host") or t.get("name", "") for t in template.get("parentTemplates", [])),
            "tags": sorted(
                [{"tag": t.get("tag", ""), "value": t.get("value", "")} for t in template.get("tags", [])],
                key=lambda x: (x["tag"], x["value"]),
            ),
            "macros": macros,
        })

    def compare_templates(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        keys = sorted(set(src.template_by_name) | set(dst.template_by_name))
        rows: list[dict[str, Any]] = []
        for key in keys:
            s = src.template_by_name.get(key)
            d = dst.template_by_name.get(key)
            obj = s or d or {}
            row = _base_row(
                key, str(obj.get("name") or obj.get("host") or key), None,
                self._template_config(s) if s else None,
                self._template_config(d) if d else None,
            )
            secret = any(str(m.get("type", "0")) == "1" for m in (s or {}).get("macros", [])) or any(str(m.get("type", "0")) == "1" for m in (d or {}).get("macros", []))
            if secret:
                row["warning"] = True
                row["notes"].append("Template possui macro SECRET_TEXT; presença/tipo são comparados, mas o valor secreto não é retornado pela API.")
            rows.append(row)
        return rows

    def compare_hosts(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        keys = sorted(set(src.host_by_name) | set(dst.host_by_name))
        return [
            _base_row(
                key,
                src.host_by_name.get(key, dst.host_by_name.get(key, {})).get("name", key),
                key,
                self._host_config(src.host_by_name[key]) if key in src.host_by_name else None,
                self._host_config(dst.host_by_name[key]) if key in dst.host_by_name else None,
            )
            for key in keys
        ]

    def compare_items(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        sm = {f"{_host_name(i)}::{i.get('key_', '')}": i for i in src.items}
        dm = {f"{_host_name(i)}::{i.get('key_', '')}": i for i in dst.items}
        rows = []
        for key in sorted(set(sm) | set(dm)):
            obj = sm.get(key) or dm.get(key) or {}
            host = _host_name(obj)
            rows.append(_base_row(
                key, str(obj.get("name") or obj.get("key_") or key), host,
                self._item_config(src, sm[key]) if key in sm else None,
                self._item_config(dst, dm[key]) if key in dm else None,
            ))
        return rows

    @staticmethod
    def _pair_multimap(
        source: Iterable[dict[str, Any]], target: Iterable[dict[str, Any]],
        key_fn: Callable[[dict[str, Any]], str], sort_fn: Callable[[dict[str, Any]], Any]
    ) -> list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]]:
        sm: dict[str, list[dict[str, Any]]] = defaultdict(list)
        dm: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for x in source: sm[key_fn(x)].append(x)
        for x in target: dm[key_fn(x)].append(x)
        out = []
        for base in sorted(set(sm) | set(dm)):
            sl = sorted(sm.get(base, []), key=sort_fn)
            dl = sorted(dm.get(base, []), key=sort_fn)
            for idx in range(max(len(sl), len(dl))):
                out.append((f"{base}#{idx+1}" if max(len(sl), len(dl)) > 1 else base,
                            sl[idx] if idx < len(sl) else None,
                            dl[idx] if idx < len(dl) else None))
        return out

    def compare_triggers(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        pairs = self._pair_multimap(src.triggers, dst.triggers, _trigger_owner_key, lambda x: str(x.get("expression", "")))
        rows = []
        for key, s, d in pairs:
            obj = s or d or {}
            host = "|".join(sorted(str(h.get("host", "")) for h in obj.get("hosts", [])))
            rows.append(_base_row(key, str(obj.get("description") or key), host,
                                  self._trigger_config(s, src) if s else None,
                                  self._trigger_config(d, dst) if d else None))
        return rows

    def compare_discoveries(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        sm = {f"{_host_name(i)}::{i.get('key_', '')}": i for i in src.discoveries}
        dm = {f"{_host_name(i)}::{i.get('key_', '')}": i for i in dst.discoveries}
        rows = []
        for key in sorted(set(sm) | set(dm)):
            obj = sm.get(key) or dm.get(key) or {}
            rows.append(_base_row(key, str(obj.get("name") or obj.get("key_") or key), _host_name(obj),
                                  self._lld_config(src, sm[key]) if key in sm else None,
                                  self._lld_config(dst, dm[key]) if key in dm else None))
        return rows

    @staticmethod
    def _tag_map(snap: ScopedSnapshot) -> dict[str, dict[str, Any]]:
        values: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        names: dict[tuple[str, str, str], str] = {}
        for host in snap.hosts:
            owner = str(host.get("host", ""))
            for t in host.get("tags", []):
                k = ("host", owner, str(t.get("tag", "")))
                values[k].add(str(t.get("value", "")))
                names[k] = str(host.get("name") or owner)
            for t in host.get("inheritedTags", []):
                k = ("host_inherited", owner, str(t.get("tag", "")))
                values[k].add(str(t.get("value", "")))
                names[k] = str(host.get("name") or owner)
        for item in snap.items:
            owner = f"{_host_name(item)}::{item.get('key_', '')}"
            for t in item.get("tags", []):
                k = ("item", owner, str(t.get("tag", "")))
                values[k].add(str(t.get("value", "")))
                names[k] = str(item.get("name") or item.get("key_", ""))
        for trig in snap.triggers:
            owner = _trigger_owner_key(trig)
            for t in trig.get("tags", []):
                k = ("trigger", owner, str(t.get("tag", "")))
                values[k].add(str(t.get("value", "")))
                names[k] = str(trig.get("description") or owner)
        return {
            f"{kind}:{owner}::{tag}": {"owner_type": kind, "owner": owner, "tag": tag, "values": sorted(vals), "display": names[(kind, owner, tag)]}
            for (kind, owner, tag), vals in values.items()
        }

    def compare_tags(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        sm, dm = self._tag_map(src), self._tag_map(dst)
        rows = []
        for key in sorted(set(sm) | set(dm)):
            obj = sm.get(key) or dm.get(key) or {}
            owner = str(obj.get("owner", ""))
            host = owner.split("::", 1)[0]
            row = _base_row(key, f"{obj.get('owner_type', '')}: {obj.get('tag', '')}", host,
                            sm.get(key), dm.get(key))
            rows.append(row)
        return rows

    @staticmethod
    def _macro_map(snap: ScopedSnapshot) -> dict[str, dict[str, Any]]:
        out = {}
        for host in snap.hosts:
            host_name = str(host.get("host", ""))
            for macro in host.get("macros", []):
                mname = str(macro.get("macro", ""))
                mtype = str(macro.get("type", "0"))
                secret = mtype == "1"
                out[f"{host_name}::{mname}"] = {
                    "host": host_name,
                    "macro": mname,
                    "type": mtype,
                    "value": "<secret-not-comparable>" if secret else macro.get("value", ""),
                    "description": macro.get("description", ""),
                    "secret": secret,
                }
        return out

    def compare_macros(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        sm, dm = self._macro_map(src), self._macro_map(dst)
        rows = []
        for key in sorted(set(sm) | set(dm)):
            obj = sm.get(key) or dm.get(key) or {}
            row = _base_row(key, str(obj.get("macro") or key), str(obj.get("host") or key.split("::", 1)[0]), sm.get(key), dm.get(key))
            if sm.get(key, {}).get("secret") or dm.get(key, {}).get("secret"):
                row["warning"] = True
                row["notes"].append("Macro SECRET_TEXT: o valor não é comparado; tipo/presença/descrição continuam comparáveis.")
            rows.append(row)
        return rows

    @staticmethod
    def _interface_rows(snap: ScopedSnapshot) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for host in snap.hosts:
            host_name = str(host.get("host", ""))
            grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
            for i in host.get("interfaces", []):
                grouped[(str(i.get("type", "")), str(i.get("main", "")))].append(i)
            for (itype, main), vals in grouped.items():
                vals = sorted(vals, key=lambda x: (str(x.get("ip", "")), str(x.get("dns", "")), str(x.get("port", ""))))
                for idx, i in enumerate(vals, start=1):
                    key = f"{host_name}::{itype}:{main}:{idx}"
                    out[key] = {
                        "host": host_name,
                        "type": itype,
                        "type_name": _interface_type_name(itype),
                        "main": main,
                        "useip": str(i.get("useip", "")),
                        "ip": i.get("ip", ""),
                        "dns": i.get("dns", ""),
                        "port": i.get("port", ""),
                        "available": str(i.get("available", "0")),
                        "error": i.get("error", ""),
                        "errors_from": i.get("errors_from", "0"),
                        "details": _clean_secretish(i.get("details", {})),
                    }
        return out

    def compare_interfaces(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        sm, dm = self._interface_rows(src), self._interface_rows(dst)
        rows = []
        for key in sorted(set(sm) | set(dm)):
            obj = sm.get(key) or dm.get(key) or {}
            row = _base_row(key, f"{obj.get('type_name', 'Interface')} {obj.get('ip') or obj.get('dns') or ''}", obj.get("host"), sm.get(key), dm.get(key))
            broken_s = str(sm.get(key, {}).get("available", "0")) == "2" or bool(sm.get(key, {}).get("error"))
            broken_d = str(dm.get(key, {}).get("available", "0")) == "2" or bool(dm.get(key, {}).get("error"))
            if broken_s or broken_d:
                row["warning"] = True
                row["issue_state"] = "both" if broken_s and broken_d else "source" if broken_s else "target"
                row["notes"].append("Interface indisponível em " + ("ambos os ambientes" if broken_s and broken_d else "Zabbix 1" if broken_s else "Zabbix 2"))
            rows.append(row)
        return rows

    def compare_unsupported(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        def issue_map(snap: ScopedSnapshot) -> dict[str, dict[str, Any]]:
            out = {}
            for item in snap.items:
                if str(item.get("state", "0")) == "1" or item.get("error"):
                    key = f"item:{_host_name(item)}::{item.get('key_', '')}"
                    out[key] = {"kind": "item", "host": _host_name(item), "name": item.get("name"), "key": item.get("key_"), "error": item.get("error", ""), "state": item.get("state")}
            for trig in snap.triggers:
                if str(trig.get("state", "0")) == "1" or trig.get("error"):
                    tkey = _trigger_owner_key(trig)
                    key = f"trigger:{tkey}"
                    out[key] = {"kind": "trigger", "host": "|".join(sorted(h.get("host", "") for h in trig.get("hosts", []))), "name": trig.get("description"), "error": trig.get("error", ""), "state": trig.get("state")}
            for rule in snap.discoveries:
                if str(rule.get("state", "0")) == "1" or rule.get("error"):
                    key0 = f"{_host_name(rule)}::{rule.get('key_', '')}"
                    out[f"lld:{key0}"] = {"kind": "lld", "host": _host_name(rule), "name": rule.get("name"), "key": rule.get("key_"), "error": rule.get("error", ""), "state": rule.get("state")}
            return out
        sm, dm = issue_map(src), issue_map(dst)
        rows = []
        for key in sorted(set(sm) | set(dm)):
            obj = sm.get(key) or dm.get(key) or {}
            row = _base_row(key, f"{obj.get('kind', '')}: {obj.get('name') or obj.get('key') or key}", obj.get("host"), sm.get(key), dm.get(key))
            row["warning"] = True
            row["issue_state"] = "both" if key in sm and key in dm else "source" if key in sm else "target"
            rows.append(row)
        return rows

    def compare_lld_health(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        def lld_health(snap: ScopedSnapshot) -> dict[str, dict[str, Any]]:
            out: dict[str, dict[str, Any]] = {}
            discovered_by_rule: dict[str, dict[str, int]] = defaultdict(lambda: {"items": 0, "lost_items": 0})
            for item in snap.items:
                dr = item.get("discoveryRule") or {}
                if not dr:
                    continue
                rule_key = f"{_host_name(item)}::{dr.get('key_', '')}"
                discovered_by_rule[rule_key]["items"] += 1
                idisc = item.get("itemDiscovery") or {}
                if str(idisc.get("status", "0")) == "1":
                    discovered_by_rule[rule_key]["lost_items"] += 1
            prototypes_by_rule: dict[str, int] = defaultdict(int)
            for proto in snap.item_prototypes:
                dr = proto.get("discoveryRule") or {}
                key = f"{_host_name(proto)}::{dr.get('key_', '')}"
                prototypes_by_rule[key] += 1
            for rule in snap.discoveries:
                key = f"{_host_name(rule)}::{rule.get('key_', '')}"
                out[key] = {
                    "host": _host_name(rule),
                    "name": rule.get("name"),
                    "key": rule.get("key_"),
                    "status": rule.get("status"),
                    "state": rule.get("state"),
                    "error": rule.get("error", ""),
                    "discovered_items": discovered_by_rule[key]["items"],
                    "lost_items": discovered_by_rule[key]["lost_items"],
                    "item_prototypes": prototypes_by_rule[key],
                }
            return out
        sm, dm = lld_health(src), lld_health(dst)
        rows = []
        for key in sorted(set(sm) | set(dm)):
            obj = sm.get(key) or dm.get(key) or {}
            row = _base_row(key, str(obj.get("name") or obj.get("key") or key), obj.get("host"), sm.get(key), dm.get(key))
            health_bad = any([
                str(sm.get(key, {}).get("state", "0")) == "1", bool(sm.get(key, {}).get("error")), int(sm.get(key, {}).get("lost_items", 0) or 0) > 0,
                str(dm.get(key, {}).get("state", "0")) == "1", bool(dm.get(key, {}).get("error")), int(dm.get(key, {}).get("lost_items", 0) or 0) > 0,
            ])
            if health_bad:
                row["warning"] = True
                row["notes"].append("Há erro/estado não suportado ou recurso LLD marcado como perdido em pelo menos um ambiente.")
            rows.append(row)
        return rows

    def compare_data(self, src: ScopedSnapshot, dst: ScopedSnapshot, front: ComparisonFrontModel) -> list[dict[str, Any]]:
        sm = {f"{_host_name(i)}::{i.get('key_', '')}": i for i in src.items if str(i.get("status", "0")) == "0"}
        dm = {f"{_host_name(i)}::{i.get('key_', '')}": i for i in dst.items if str(i.get("status", "0")) == "0"}
        now = int(time.time())
        stale_after = front.data_stale_after_minutes * 60
        rows = []
        for key in sorted(set(sm) | set(dm)):
            s, d = sm.get(key), dm.get(key)
            obj = s or d or {}
            host = _host_name(obj)
            def runtime(x: dict[str, Any] | None) -> dict[str, Any] | None:
                if not x: return None
                clock = int(x.get("lastclock") or 0)
                return {
                    "name": x.get("name"), "key": x.get("key_"), "value_type": x.get("value_type"),
                    "lastvalue": x.get("lastvalue", ""), "lastclock": clock,
                    "age_seconds": now - clock if clock else None,
                    "state": x.get("state"), "error": x.get("error", ""),
                }
            sr, dr = runtime(s), runtime(d)
            if sr is None or dr is None:
                row = _base_row(key, str(obj.get("name") or obj.get("key_") or key), host, sr, dr)
            else:
                value_equal = _numeric_equal(sr.get("lastvalue"), dr.get("lastvalue"), front.numeric_value_tolerance)
                sc, dc = int(sr.get("lastclock") or 0), int(dr.get("lastclock") or 0)
                clock_equal = bool(sc and dc and abs(sc-dc) <= front.data_clock_tolerance_seconds)
                differences = []
                if not value_equal:
                    differences.append({"field": "lastvalue", "source": sr.get("lastvalue"), "target": dr.get("lastvalue")})
                if not clock_equal:
                    differences.append({"field": "lastclock_delta_seconds", "source": sc, "target": dc, "delta": abs(sc-dc) if sc and dc else None})
                row = {"key": key, "name": str(obj.get("name") or obj.get("key_") or key), "host": host,
                       "status": "different" if differences else "equal", "source": sr, "target": dr,
                       "differences": differences, "notes": []}
            if sr and dr:
                stale_s = not sr["lastclock"] or now - int(sr["lastclock"]) > stale_after
                stale_d = not dr["lastclock"] or now - int(dr["lastclock"]) > stale_after
                if stale_s or stale_d:
                    row["warning"] = True
                    row["stale"] = "both" if stale_s and stale_d else "source" if stale_s else "target"
                    row["notes"].append("Último dado está além da janela considerada recente em " + ("ambos" if stale_s and stale_d else "Zabbix 1" if stale_s else "Zabbix 2"))
            rows.append(row)
        return rows

    def current_problems(self, src: ScopedSnapshot, dst: ScopedSnapshot) -> list[dict[str, Any]]:
        def fetch(snap: ScopedSnapshot) -> dict[str, list[dict[str, Any]]]:
            if not snap.hostids: return {}
            problems = snap._call_by_hosts("problem.get", {
                "output": ["eventid", "objectid", "clock", "name", "severity", "acknowledged", "suppressed"],
                "source": 0, "object": 0, "selectTags": "extend", "recent": False,
            }, "problem.get")
            # A trigger can reference hosts that caem em lotes diferentes;
            # dedupe por eventid para não duplicar o mesmo problema.
            unique = {str(p.get("eventid") or f"{p.get('objectid')}:{p.get('clock')}"): p for p in problems}
            out: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for p in unique.values():
                key = snap.trigger_key_by_id(p.get("objectid"))
                out[key].append({"trigger": key, "clock": int(p.get("clock") or 0), "name": p.get("name"), "severity": p.get("severity"), "acknowledged": p.get("acknowledged"), "suppressed": p.get("suppressed"), "tags": p.get("tags", [])})
            return out
        sm, dm = fetch(src), fetch(dst)
        rows = []
        for key in sorted(set(sm) | set(dm)):
            sl, dl = sm.get(key, []), dm.get(key, [])
            s = sorted(sl, key=lambda x: (x["clock"], x.get("name", "")))[-1] if sl else None
            d = sorted(dl, key=lambda x: (x["clock"], x.get("name", "")))[-1] if dl else None
            host = key.split("::", 1)[0]
            rows.append(_base_row(key, (s or d or {}).get("name") or key, host, s, d))
        return rows

    def compare_events(self, src: ScopedSnapshot, dst: ScopedSnapshot, front: ComparisonFrontModel) -> tuple[list[dict[str, Any]], list[str]]:
        now = int(time.time())
        time_from = now - front.event_window_hours * 3600
        warnings: list[str] = []
        def fetch(snap: ScopedSnapshot, side: str) -> list[dict[str, Any]]:
            if not snap.hostids: return []
            host_chunks = list(snap._chunks(snap.hostids, snap.batch_size))
            # Oversample each batch, then keep the newest N globally.  This
            # protects event.get from a huge hostids filter while retaining a
            # deterministic global cap.
            per_batch_limit = max(100, min(front.max_events_per_side, math.ceil(front.max_events_per_side / max(1, len(host_chunks))) * 2))
            collected: list[dict[str, Any]] = []
            truncated_batches = 0
            for idx, host_chunk in enumerate(host_chunks, start=1):
                snap._log(f"event.get: lote {idx}/{len(host_chunks)} ({len(host_chunk)} hosts; limit={per_batch_limit})")
                rows = snap.client.call("event.get", {
                    "output": ["eventid", "objectid", "clock", "value", "name", "severity", "acknowledged"],
                    "hostids": host_chunk, "source": 0, "object": 0, "time_from": time_from,
                    "selectTags": "extend", "sortfield": ["clock", "eventid"], "sortorder": "DESC",
                    "limit": per_batch_limit,
                })
                if len(rows) >= per_batch_limit:
                    truncated_batches += 1
                collected.extend(rows)
                snap._log(f"event.get: lote {idx}/{len(host_chunks)} retornou {len(rows)} evento(s)")
            unique = {str(ev.get("eventid") or f"{ev.get('objectid')}:{ev.get('clock')}:{ev.get('value')}"): ev for ev in collected}
            events = sorted(unique.values(), key=lambda x: (int(x.get("clock") or 0), str(x.get("eventid") or "")), reverse=True)[:front.max_events_per_side]
            if len(unique) > front.max_events_per_side:
                warnings.append(f"{side}: {len(unique)} eventos encontrados nos lotes; comparando somente os {front.max_events_per_side} mais recentes.")
            if truncated_batches:
                warnings.append(f"{side}: {truncated_batches} lote(s) de event.get atingiram o limite por lote; reduza a janela ou aumente max_events_per_side se precisar de cobertura mais ampla.")
            out = []
            for ev in sorted(events, key=lambda x: (int(x.get("clock") or 0), str(x.get("eventid") or ""))):
                trigger = snap.trigger_key_by_id(ev.get("objectid"))
                out.append({
                    "trigger": trigger, "clock": int(ev.get("clock") or 0), "value": str(ev.get("value", "")),
                    "name": ev.get("name", ""), "severity": str(ev.get("severity", "")),
                    "acknowledged": ev.get("acknowledged"), "tags": ev.get("tags", []),
                })
            return out
        se, de = fetch(src, "Zabbix 1"), fetch(dst, "Zabbix 2")
        sgroups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        dgroups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for ev in se: sgroups[(ev["trigger"], ev["value"], ev["severity"])].append(ev)
        for ev in de: dgroups[(ev["trigger"], ev["value"], ev["severity"])].append(ev)
        rows = []
        for base in sorted(set(sgroups) | set(dgroups)):
            sl = sorted(sgroups.get(base, []), key=lambda x: x["clock"])
            dl = sorted(dgroups.get(base, []), key=lambda x: x["clock"])
            used: set[int] = set()
            for idx, s in enumerate(sl):
                candidates = [(abs(s["clock"] - d["clock"]), j, d) for j, d in enumerate(dl) if j not in used]
                candidates.sort(key=lambda x: x[0])
                match = candidates[0] if candidates and candidates[0][0] <= front.event_clock_tolerance_seconds else None
                if match:
                    delta, j, d = match
                    used.add(j)
                    row = _base_row(f"event:{base}:{s['clock']}:{idx}", s.get("name") or base[0], base[0].split("::", 1)[0],
                                    {**s, "eventid": None}, {**d, "eventid": None})
                    # Clock difference within tolerance is expected and not a config divergence.
                    row["differences"] = [x for x in row["differences"] if x["field"] != "clock"]
                    row["status"] = "different" if row["differences"] else "equal"
                    row["clock_delta_seconds"] = delta
                    rows.append(row)
                else:
                    rows.append(_base_row(f"event:{base}:{s['clock']}:{idx}", s.get("name") or base[0], base[0].split("::", 1)[0], s, None))
            for j, d in enumerate(dl):
                if j not in used:
                    rows.append(_base_row(f"event:{base}:{d['clock']}:target:{j}", d.get("name") or base[0], base[0].split("::", 1)[0], None, d))
        return sorted(rows, key=lambda r: max(int((r.get("source") or {}).get("clock", 0)), int((r.get("target") or {}).get("clock", 0))), reverse=True), warnings

    def compare_section(self, section: str, src: ScopedSnapshot, dst: ScopedSnapshot, front: ComparisonFrontModel) -> tuple[list[dict[str, Any]], list[str]]:
        warnings = list(src.warnings) + list(dst.warnings)
        handlers: dict[str, Callable[[], list[dict[str, Any]]]] = {
            "hosts": lambda: self.compare_hosts(src, dst),
            "templates": lambda: self.compare_templates(src, dst),
            "items": lambda: self.compare_items(src, dst),
            "triggers": lambda: self.compare_triggers(src, dst),
            "discoveries": lambda: self.compare_discoveries(src, dst),
            "tags": lambda: self.compare_tags(src, dst),
            "macros": lambda: self.compare_macros(src, dst),
            "interfaces": lambda: self.compare_interfaces(src, dst),
            "unsupported": lambda: self.compare_unsupported(src, dst),
            "lld_health": lambda: self.compare_lld_health(src, dst),
            "data": lambda: self.compare_data(src, dst, front),
            "problems": lambda: self.current_problems(src, dst),
        }
        if section == "events":
            rows, extra = self.compare_events(src, dst, front)
            warnings.extend(extra)
            return rows, warnings
        if section not in handlers:
            raise ValueError(f"Seção desconhecida: {section}")
        return handlers[section](), warnings

    def response(self, section: str, src: ScopedSnapshot, dst: ScopedSnapshot, front: ComparisonFrontModel) -> dict[str, Any]:
        rows, warnings = self.compare_section(section, src, dst, front)
        return {
            "section": section,
            "front": front.model_dump(),
            "versions": {"source": src.version, "target": dst.version},
            "host_counts": {"source": len(src.hosts), "target": len(dst.hosts)},
            "counts": _counts(rows),
            "rows": rows,
            "warnings": warnings,
            "generated_at": int(time.time()),
        }
