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
