import sys

import pytest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.zabbix_sync import (  # noqa: E402
    Snapshot,
    SyncEngine,
    UnresolvedReference,
    _sanitize_mediatype,
    _sanitize_script,
    _script_key,
    resolve_dependencies,
)


def empty_by_name():
    return {c: {} for c in Snapshot.CATEGORIES}


def test_mediatype_webhook_filters_email_fields():
    src = {
        "mediatypeid": "9",
        "name": "Webhook",
        "type": "4",
        "status": "1",
        "script": "return 'ok';",
        "timeout": "30s",
        "parameters": [{"name": "URL", "value": "https://example.invalid"}],
        "smtp_server": "must-not-leak",
        "exec_path": "must-not-leak",
        "show_event_menu": "0",
        "event_menu_url": "must-not-leak",
    }
    out = _sanitize_mediatype(src, include_secret=False)
    assert out["name"] == "Webhook"
    assert out["script"] == "return 'ok';"
    assert "smtp_server" not in out
    assert "exec_path" not in out
    assert "event_menu_url" not in out
    assert "mediatypeid" not in out


def test_script_manual_filters_unsupported_fields():
    src = {
        "scriptid": "10",
        "name": "Echo",
        "type": "0",
        "scope": "2",
        "command": "echo hi",
        "execute_on": "1",
        "usrgrpid": "7",
        "groupid": "0",
        "host_access": "2",
        "url": "must-not-leak",
        "password": "must-not-leak",
        "manualinput": "0",
        "manualinput_prompt": "must-not-leak",
    }
    out = _sanitize_script(src, include_secret=False)
    assert out["command"] == "echo hi"
    assert out["usrgrpid"] == "7"
    assert "url" not in out
    assert "password" not in out
    assert "manualinput_prompt" not in out
    assert "scriptid" not in out


def test_action_dependency_closure():
    by_name = empty_by_name()
    by_name["mediatypes"]["Mail"] = {"name": "Mail", "mediatypeid": "21"}
    by_name["usergroups"]["NOC"] = {"name": "NOC", "usrgrpid": "31"}
    by_name["scripts"]["Restart"] = {"name": "Restart", "scriptid": "41", "usrgrpid": "31"}
    by_name["actions"]["Notify"] = {
        "name": "Notify",
        "operations": [{
            "opmessage": {"mediatypeid": "21"},
            "opmessage_grp": [{"usrgrpid": "31"}],
            "opcommand": {"scriptid": "41"},
        }],
        "recovery_operations": [],
        "update_operations": [],
    }
    source = SimpleNamespace(
        by_name=by_name,
        mediatype_id_name={"21": "Mail"},
        usrgrp_id_name={"31": "NOC"},
        script_id_name={"41": "Restart"},
        user_id_name={},
        role_id_name={},
    )
    selected, auto = resolve_dependencies(source, {"actions": ["Notify"]}, True)
    assert "Notify" in selected["actions"]
    assert "Mail" in selected["mediatypes"]
    assert "NOC" in selected["usergroups"]
    assert "Restart" in selected["scripts"]
    assert auto["mediatypes"] == ["Mail"]


def test_new_user_payload_maps_names_and_requires_temp_password():
    engine = SyncEngine(None, None)  # clients are not used by _payload
    src_user = {
        "userid": "5",
        "username": "alice",
        "name": "Alice",
        "surname": "NOC",
        "roleid": "11",
        "role": {"roleid": "11", "name": "Operator"},
        "usrgrps": [{"usrgrpid": "12", "name": "NOC"}],
        "medias": [{
            "mediaid": "99",
            "mediatypeid": "13",
            "sendto": "alice@example.invalid",
            "active": "0",
            "severity": "63",
            "period": "1-7,00:00-24:00",
            "provisioned": "1",
            "userdirectory_mediaid": "123",
        }],
        "provisioned": "0",
        "userdirectoryid": "0",
    }
    source = SimpleNamespace(
        role_id_name={"11": "Operator"},
        mediatype_id_name={"13": "Mail"},
    )
    target = SimpleNamespace(
        role_name_id={"Operator": "111"},
        usrgrp_name_id={"NOC": "112"},
        mediatype_name_id={"Mail": "113"},
    )
    payload, warnings = engine._payload("users", src_user, source, target, "Temp-123!", creating=True)
    assert payload["roleid"] == "111"
    assert payload["usrgrps"] == [{"usrgrpid": "112"}]
    assert payload["medias"][0]["mediatypeid"] == "113"
    assert "provisioned" not in payload["medias"][0]
    assert "userdirectory_mediaid" not in payload["medias"][0]
    assert payload["passwd"] == "Temp-123!"
    assert warnings


def test_preview_target_allows_planned_internal_dependency_only():
    target = SimpleNamespace(
        role_name_id={}, role_id_name={},
        usrgrp_name_id={}, usrgrp_id_name={},
        mediatype_name_id={}, mediatype_id_name={},
        script_name_id={}, script_id_name={},
        user_name_id={}, user_id_name={},
    )
    selected = {c: set() for c in Snapshot.CATEGORIES}
    selected["roles"].add("Operator")
    selected["mediatypes"].add("Mail")
    planned = SyncEngine._planned_target(target, selected)
    assert planned.role_name_id["Operator"].startswith("__planned__:roles:")
    assert planned.mediatype_name_id["Mail"].startswith("__planned__:mediatypes:")
    assert target.role_name_id == {}


def test_role_payload_remaps_moduleid_and_drops_empty_reference():
    engine = SyncEngine(None, None)
    src_role = {
        "roleid": "91",
        "name": "NOC Role",
        "type": "2",
        "readonly": "0",
        "rules": {
            "modules": [
                {"moduleid": "", "status": "1"},
                {"moduleid": "7", "status": "0"},
            ],
            "modules.default_access": "1",
            "api.access": "1",
        },
    }
    source = SimpleNamespace(module_dbid_key={"7": "clock"})
    target = SimpleNamespace(module_key_dbid={"clock": "207"})
    payload, warnings = engine._payload("roles", src_role, source, target, "", creating=True)
    assert payload["name"] == "NOC Role"
    assert payload["type"] == "2"
    assert payload["rules"]["modules"] == [{"moduleid": "207", "status": "0"}]
    assert payload["rules"]["modules.default_access"] == "1"
    assert any("vazia" in w for w in warnings)


def test_role_payload_blocks_when_frontend_module_is_missing_in_target():
    engine = SyncEngine(None, None)
    src_role = {
        "name": "Role with module",
        "type": "2",
        "rules": {"modules": [{"moduleid": "7", "status": "1"}]},
    }
    source = SimpleNamespace(module_dbid_key={"7": "custom.module"})
    target = SimpleNamespace(module_key_dbid={})
    with pytest.raises(UnresolvedReference, match="custom.module"):
        engine._payload("roles", src_role, source, target, "", creating=True)


def test_role_canonical_uses_stable_module_key_not_database_id():
    src_snapshot = SimpleNamespace(module_dbid_key={"7": "clock"})
    dst_snapshot = SimpleNamespace(module_dbid_key={"207": "clock"})
    src_role = {
        "roleid": "1", "name": "NOC", "type": "2", "readonly": "0",
        "rules": {"modules": [{"moduleid": "7", "status": "1"}], "modules.default_access": "1"},
    }
    dst_role = {
        "roleid": "9", "name": "NOC", "type": "2", "readonly": "0",
        "rules": {"modules": [{"moduleid": "207", "status": "1"}], "modules.default_access": "1"},
    }
    assert Snapshot.canonical(src_snapshot, "roles", src_role) == Snapshot.canonical(dst_snapshot, "roles", dst_role)


def test_role_payload_remaps_serviceids_by_service_name():
    engine = SyncEngine(None, None)
    src_role = {
        "name": "Service Operator",
        "type": "2",
        "rules": {
            "services.read.mode": "0",
            "services.read.list": [{"serviceid": "15"}],
            "services.write.mode": "0",
            "services.write.list": [{"serviceid": "16"}],
        },
    }
    source = SimpleNamespace(
        module_dbid_key={},
        service_id_name={"15": "Checkout", "16": "Payments"},
    )

    class Target:
        module_key_dbid = {}
        def ensure_service_id(self, name):
            return {"Checkout": "915", "Payments": "916"}.get(name)

    payload, _ = engine._payload("roles", src_role, source, Target(), "", creating=True)
    assert payload["rules"]["services.read.list"] == [{"serviceid": "915"}]
    assert payload["rules"]["services.write.list"] == [{"serviceid": "916"}]
    assert payload["rules"]["services.read.list"][0]["serviceid"] != "15"
    assert payload["rules"]["services.write.list"][0]["serviceid"] != "16"


def test_role_payload_blocks_ambiguous_or_missing_service_name_in_target():
    engine = SyncEngine(None, None)
    src_role = {
        "name": "Service Operator",
        "type": "2",
        "rules": {"services.read.list": [{"serviceid": "15"}]},
    }
    source = SimpleNamespace(module_dbid_key={}, service_id_name={"15": "Checkout"})
    target = SimpleNamespace(module_key_dbid={}, ensure_service_id=lambda name: None)
    with pytest.raises(UnresolvedReference, match="Checkout"):
        engine._payload("roles", src_role, source, target, "", creating=True)


def test_role_canonical_uses_service_name_not_database_serviceid():
    src_snapshot = SimpleNamespace(module_dbid_key={}, service_id_name={"15": "Checkout"})
    dst_snapshot = SimpleNamespace(module_dbid_key={}, service_id_name={"915": "Checkout"})
    src_role = {
        "name": "Service Operator", "type": "2",
        "rules": {"services.read.mode": "0", "services.read.list": [{"serviceid": "15"}]},
    }
    dst_role = {
        "name": "Service Operator", "type": "2",
        "rules": {"services.read.mode": "0", "services.read.list": [{"serviceid": "915"}]},
    }
    assert Snapshot.canonical(src_snapshot, "roles", src_role) == Snapshot.canonical(dst_snapshot, "roles", dst_role)


def test_usergroup_payload_remaps_all_group_references_to_target_ids():
    engine = SyncEngine(None, None)
    src = {
        "name": "NOC",
        "hostgroup_rights": [{"id": "11", "permission": "2"}],
        "templategroup_rights": [{"id": "12", "permission": "3"}],
        "tag_filters": [{"groupid": "11", "tag": "customer", "value": "A"}],
    }
    source = SimpleNamespace(
        hostgroup_id_name={"11": "Customers"},
        templategroup_id_name={"12": "Templates/Customers"},
    )
    target = SimpleNamespace(
        hostgroup_name_id={"Customers": "111"},
        templategroup_name_id={"Templates/Customers": "112"},
    )
    payload, _ = engine._payload("usergroups", src, source, target, "", creating=True)
    assert payload["hostgroup_rights"] == [{"id": "111", "permission": "2"}]
    assert payload["templategroup_rights"] == [{"id": "112", "permission": "3"}]
    assert payload["tag_filters"][0]["groupid"] == "111"


def test_script_payload_remaps_usergroup_and_hostgroup_to_target_ids():
    engine = SyncEngine(None, None)
    src = {
        "name": "Restart", "type": "0", "scope": "2", "command": "echo ok",
        "usrgrpid": "21", "groupid": "22", "host_access": "2",
    }
    source = SimpleNamespace(
        usrgrp_id_name={"21": "NOC"}, hostgroup_id_name={"22": "Linux"},
    )
    target = SimpleNamespace(
        usrgrp_name_id={"NOC": "121"}, hostgroup_name_id={"Linux": "122"},
    )
    payload, _ = engine._payload("scripts", src, source, target, "", creating=True)
    assert payload["usrgrpid"] == "121"
    assert payload["groupid"] == "122"


def test_action_operation_strips_local_row_ids_and_remaps_logical_references():
    engine = SyncEngine(None, None)
    op = {
        "operationid": "500",
        "actionid": "600",
        "opmessage": {"mediatypeid": "31", "default_msg": "1"},
        "opmessage_grp": [{"opmessage_grpid": "501", "operationid": "500", "usrgrpid": "32"}],
        "opmessage_usr": [{"opmessage_usrid": "502", "operationid": "500", "userid": "33"}],
        "opcommand": {"operationid": "500", "scriptid": "34"},
        "opcommand_hst": [{"opcommand_hstid": "503", "operationid": "500", "hostid": "35"}],
        "opcommand_grp": [{"opcommand_grpid": "504", "operationid": "500", "groupid": "36"}],
        "opgroup": [{"opgroupid": "505", "operationid": "500", "groupid": "36"}],
        "optemplate": [{"optemplateid": "506", "operationid": "500", "templateid": "37"}],
        "opconditions": [{"opconditionid": "507", "operationid": "500", "conditiontype": "14", "operator": "0", "value": "1"}],
    }
    source = SimpleNamespace(
        mediatype_id_name={"31": "Mail"}, usrgrp_id_name={"32": "NOC"},
        user_id_name={"33": "alice"}, script_id_name={"34": "Restart"},
        host_id_name={"35": "host-a"}, hostgroup_id_name={"36": "Linux"},
        template_id_name={"37": "Template OS"},
    )
    target = SimpleNamespace(
        mediatype_name_id={"Mail": "131"}, usrgrp_name_id={"NOC": "132"},
        user_name_id={"alice": "133"}, script_name_id={"Restart": "134"},
        hostgroup_name_id={"Linux": "136"},
        ensure_host_id=lambda name: "135" if name == "host-a" else None,
        ensure_template_id=lambda name: "137" if name == "Template OS" else None,
    )
    engine._map_operation_to_target(op, source, target)
    assert op["opmessage"]["mediatypeid"] == "131"
    assert op["opmessage_grp"] == [{"usrgrpid": "132"}]
    assert op["opmessage_usr"] == [{"userid": "133"}]
    assert op["opcommand"] == {"scriptid": "134"}
    assert op["opcommand_hst"] == [{"hostid": "135"}]
    assert op["opcommand_grp"] == [{"groupid": "136"}]
    assert op["opgroup"] == [{"groupid": "136"}]
    assert op["optemplate"] == [{"templateid": "137"}]
    assert op["opconditions"] == [{"conditiontype": "14", "operator": "0", "value": "1"}]
    for source_local in ("500", "501", "502", "503", "504", "505", "506", "507"):
        assert source_local not in str(op)


def test_action_current_host_zero_is_semantic_sentinel_not_an_instance_id():
    engine = SyncEngine(None, None)
    op = {"opcommand_hst": [{"hostid": "0"}]}
    source = SimpleNamespace(
        mediatype_id_name={}, usrgrp_id_name={}, user_id_name={}, script_id_name={},
        host_id_name={}, hostgroup_id_name={}, template_id_name={},
    )
    target = SimpleNamespace(
        mediatype_name_id={}, usrgrp_name_id={}, user_name_id={}, script_name_id={},
        hostgroup_name_id={}, ensure_host_id=lambda name: None, ensure_template_id=lambda name: None,
    )
    engine._map_operation_to_target(op, source, target)
    assert op == {"opcommand_hst": [{"hostid": "0"}]}


def test_script_logical_key_uses_name_and_menu_path_not_scriptid():
    assert _script_key({"scriptid": "1", "name": "Restart", "menu_path": "NOC/Linux"}) == "NOC/Linux / Restart"
    assert _script_key({"scriptid": "999", "name": "Restart", "menu_path": "NOC/Linux"}) == "NOC/Linux / Restart"
    assert _script_key({"scriptid": "2", "name": "Restart", "menu_path": "NOC/Windows"}) != "NOC/Linux / Restart"


def test_trigger_action_filter_remaps_all_id_bearing_condition_types():
    engine = SyncEngine(None, None)
    src = {
        "actionid": "900",
        "name": "Notify",
        "eventsource": "0",
        "status": "0",
        "filter": {
            "evaltype": "0",
            "eval_formula": "generated",
            "conditions": [
                {"conditiontype": "0", "operator": "0", "value": "41"},
                {"conditiontype": "1", "operator": "0", "value": "42"},
                {"conditiontype": "2", "operator": "0", "value": "43"},
                {"conditiontype": "13", "operator": "0", "value": "44"},
            ],
        },
        "operations": [], "recovery_operations": [], "update_operations": [],
    }
    source = SimpleNamespace(
        hostgroup_id_name={"41": "Linux"},
        host_id_name={"42": "host-a"},
        trigger_id_key={"43": "host-a::CPU high"},
        template_id_name={"44": "Template OS Linux"},
    )
    target = SimpleNamespace(
        hostgroup_name_id={"Linux": "141"},
        ensure_host_id=lambda name: "142" if name == "host-a" else None,
        find_trigger_ids_by_key=lambda key: ["143"] if key == "host-a::CPU high" else [],
        ensure_template_id=lambda name: "144" if name == "Template OS Linux" else None,
    )
    payload, _ = engine._payload("actions", src, source, target, "", creating=True)
    assert "actionid" not in payload
    assert "eval_formula" not in payload["filter"]
    assert [c["value"] for c in payload["filter"]["conditions"]] == ["141", "142", "143", "144"]


def test_identity_guard_blocks_source_user_role_id_not_known_by_target():
    engine = SyncEngine(None, None)
    target = SimpleNamespace(
        role_name_id={"NOC": "911"}, usrgrp_name_id={}, mediatype_name_id={},
    )
    payload = {"username": "alice", "roleid": "11", "usrgrps": [], "medias": []}
    with pytest.raises(UnresolvedReference, match="roleid='11'.*Zabbix 2"):
        engine._validate_payload_target_ids("users", payload, target)


def test_identity_guard_accepts_target_and_planned_dependency_ids():
    engine = SyncEngine(None, None)
    target = SimpleNamespace(
        role_name_id={"NOC": "__planned__:roles:NOC"},
        usrgrp_name_id={"Operators": "__planned__:usergroups:Operators"},
        mediatype_name_id={"Mail": "__planned__:mediatypes:Mail"},
    )
    payload = {
        "username": "alice",
        "roleid": "__planned__:roles:NOC",
        "usrgrps": [{"usrgrpid": "__planned__:usergroups:Operators"}],
        "medias": [{"mediatypeid": "__planned__:mediatypes:Mail", "sendto": ["a@example.com"]}],
    }
    engine._validate_payload_target_ids("users", payload, target)


def test_identity_guard_blocks_database_local_action_row_id_even_if_nested():
    engine = SyncEngine(None, None)
    target = SimpleNamespace(
        hostgroup_name_id={}, host_id_name={}, trigger_id_key={}, template_id_name={},
        usrgrp_name_id={}, user_name_id={}, mediatype_name_id={}, script_name_id={},
    )
    payload = {
        "name": "Notify", "filter": {"conditions": []},
        "operations": [{"opmessage_grp": [{"operationid": "500", "usrgrpid": "1"}]}],
        "recovery_operations": [], "update_operations": [],
    }
    with pytest.raises(UnresolvedReference, match="operationid"):
        engine._validate_payload_target_ids("actions", payload, target)


def test_identity_guard_validates_action_relations_against_target_ids():
    engine = SyncEngine(None, None)
    target = SimpleNamespace(
        hostgroup_name_id={"Linux": "141"}, host_id_name={"142": "host-a"},
        trigger_id_key={"143": "host-a::CPU high"}, template_id_name={"144": "Template OS"},
        usrgrp_name_id={"NOC": "145"}, user_name_id={"alice": "146"},
        mediatype_name_id={"Mail": "147"}, script_name_id={"Restart": "148"},
    )
    payload = {
        "name": "Notify",
        "filter": {"conditions": [
            {"conditiontype": "0", "value": "141"},
            {"conditiontype": "1", "value": "142"},
            {"conditiontype": "2", "value": "143"},
            {"conditiontype": "13", "value": "144"},
        ]},
        "operations": [{
            "opmessage": {"mediatypeid": "147"},
            "opmessage_grp": [{"usrgrpid": "145"}],
            "opmessage_usr": [{"userid": "146"}],
            "opcommand": {"scriptid": "148"},
            "opcommand_hst": [{"hostid": "0"}],
            "opcommand_grp": [{"groupid": "141"}],
            "opgroup": [{"groupid": "141"}],
            "optemplate": [{"templateid": "144"}],
        }],
        "recovery_operations": [], "update_operations": [],
    }
    engine._validate_payload_target_ids("actions", payload, target)


def test_identity_guard_blocks_usergroup_right_using_source_group_id():
    engine = SyncEngine(None, None)
    target = SimpleNamespace(
        hostgroup_name_id={"Customers": "111"}, templategroup_name_id={"Templates": "112"},
    )
    payload = {
        "name": "NOC", "hostgroup_rights": [{"id": "11", "permission": "2"}],
        "templategroup_rights": [], "tag_filters": [],
    }
    with pytest.raises(UnresolvedReference, match=r"hostgroup_rights\[0\]\.id='11'"):
        engine._validate_payload_target_ids("usergroups", payload, target)


def test_trigger_action_service_condition_remaps_serviceid_by_name():
    engine = SyncEngine(None, None)
    src = {
        "actionid": "900", "name": "Service action", "eventsource": "0", "status": "0",
        "filter": {"evaltype": "0", "conditions": [
            {"conditionid": "777", "conditiontype": "27", "operator": "0", "value": "55"}
        ]},
        "operations": [], "recovery_operations": [], "update_operations": [],
    }
    source = SimpleNamespace(
        service_id_name={"55": "Checkout"},
        hostgroup_id_name={}, host_id_name={}, trigger_id_key={}, template_id_name={},
    )
    class Target:
        service_id_name = {"955": "Checkout"}
        service_name_ids = {"Checkout": ["955"]}
        hostgroup_name_id = {}
        host_id_name = {}
        trigger_id_key = {}
        template_id_name = {}
        usrgrp_name_id = {}
        user_name_id = {}
        mediatype_name_id = {}
        script_name_id = {}
        def ensure_service_id(self, name):
            return "955" if name == "Checkout" else None
    payload, _ = engine._payload("actions", src, source, Target(), "", creating=True)
    assert payload["filter"]["conditions"][0]["value"] == "955"
    assert "conditionid" not in payload["filter"]["conditions"][0]
    engine._validate_payload_target_ids("actions", payload, Target())


def test_action_canonical_service_condition_uses_service_name_not_local_id():
    src_snapshot = SimpleNamespace(
        hostgroup_id_name={}, host_id_name={}, trigger_id_key={}, template_id_name={},
        service_id_name={"55": "Checkout"}, mediatype_id_name={}, usrgrp_id_name={},
        user_id_name={}, script_id_name={},
    )
    dst_snapshot = SimpleNamespace(
        hostgroup_id_name={}, host_id_name={}, trigger_id_key={}, template_id_name={},
        service_id_name={"955": "Checkout"}, mediatype_id_name={}, usrgrp_id_name={},
        user_id_name={}, script_id_name={},
    )
    src = {"name": "A", "filter": {"conditions": [{"conditiontype": "27", "value": "55"}]}, "operations": [], "recovery_operations": [], "update_operations": []}
    dst = {"name": "A", "filter": {"conditions": [{"conditiontype": "27", "value": "955"}]}, "operations": [], "recovery_operations": [], "update_operations": []}
    assert Snapshot._canonical_action(src_snapshot, src) == Snapshot._canonical_action(dst_snapshot, dst)


def test_identity_guard_fails_closed_on_unknown_id_shaped_field():
    engine = SyncEngine(None, None)
    target = SimpleNamespace()
    with pytest.raises(UnresolvedReference, match="mfaid"):
        engine._validate_payload_target_ids("mediatypes", {"name": "Mail", "mfaid": "77"}, target)


def test_identity_guard_allows_formulaid_because_it_is_not_database_identity():
    engine = SyncEngine(None, None)
    target = SimpleNamespace(
        hostgroup_name_id={}, host_id_name={}, trigger_id_key={}, template_id_name={},
        service_id_name={}, service_name_ids={}, usrgrp_name_id={}, user_name_id={},
        mediatype_name_id={}, script_name_id={},
    )
    payload = {
        "name": "Formula action",
        "filter": {"formula": "A", "conditions": [{"formulaid": "A", "conditiontype": "4", "value": "3"}]},
        "operations": [], "recovery_operations": [], "update_operations": [],
    }
    engine._validate_payload_target_ids("actions", payload, target)


def test_identity_guard_validates_known_id_key_even_in_unexpected_nested_shape():
    engine = SyncEngine(None, None)
    target = SimpleNamespace(
        role_name_id={"NOC": "911"}, usrgrp_name_id={}, mediatype_name_id={},
        module_key_dbid={}, service_id_name={}, service_name_ids={}, hostgroup_name_id={},
        user_name_id={}, script_name_id={}, host_id_name={}, template_id_name={},
    )
    payload = {"name": "Mail", "future_structure": {"roleid": "11"}}
    with pytest.raises(UnresolvedReference, match=r"future_structure\.roleid='11'"):
        engine._validate_payload_target_ids("mediatypes", payload, target)
