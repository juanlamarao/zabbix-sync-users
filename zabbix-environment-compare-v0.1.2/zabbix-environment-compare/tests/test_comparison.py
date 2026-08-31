from types import SimpleNamespace

from backend.app.comparison import ComparisonEngine, ScopedSnapshot, _base_row, _numeric_equal
from backend.app.models import ComparisonFrontModel


def test_base_row_ignores_presence_ids_by_callers_and_detects_content():
    assert _base_row("x", "X", None, {"name":"a"}, {"name":"a"})["status"] == "equal"
    assert _base_row("x", "X", None, {"name":"a"}, {"name":"b"})["status"] == "different"
    assert _base_row("x", "X", None, {"name":"a"}, None)["status"] == "missing"
    assert _base_row("x", "X", None, None, {"name":"a"})["status"] == "extra"


def test_numeric_tolerance():
    assert _numeric_equal("1.00", "1", 0)
    assert _numeric_equal("10", "10.05", .1)
    assert not _numeric_equal("10", "10.2", .1)
    assert not _numeric_equal("up", "down", 100)


def test_host_config_uses_names_not_ids():
    h1 = {"host":"r1","name":"Router","status":"0","description":"","inventory_mode":"-1","hostgroups":[{"groupid":"1","name":"Network"}],"parentTemplates":[{"templateid":"10","host":"T Linux"}],"interfaces":[{"interfaceid":"100","type":"1","main":"1","useip":"1","ip":"1.2.3.4","dns":"","port":"10050"}]}
    h2 = {"host":"r1","name":"Router","status":"0","description":"","inventory_mode":"-1","hostgroups":[{"groupid":"999","name":"Network"}],"parentTemplates":[{"templateid":"888","host":"T Linux"}],"interfaces":[{"interfaceid":"777","type":"1","main":"1","useip":"1","ip":"1.2.3.4","dns":"","port":"10050"}]}
    assert ComparisonEngine._host_config(h1) == ComparisonEngine._host_config(h2)


def test_data_comparison_detects_value_difference(monkeypatch):
    monkeypatch.setattr("backend.app.comparison.time.time", lambda: 1000)
    engine = ComparisonEngine(None, None)  # type: ignore[arg-type]
    src = SimpleNamespace(items=[{"itemid":"1","status":"0","name":"CPU","key_":"cpu","hosts":[{"host":"h1"}],"lastclock":"990","lastvalue":"10","value_type":"3","state":"0","error":""}])
    dst = SimpleNamespace(items=[{"itemid":"9","status":"0","name":"CPU","key_":"cpu","hosts":[{"host":"h1"}],"lastclock":"991","lastvalue":"11","value_type":"3","state":"0","error":""}])
    front = ComparisonFrontModel(id="x",name="x",source_groups=["a"],target_groups=["a"],data_clock_tolerance_seconds=10,data_stale_after_minutes=30,numeric_value_tolerance=0)
    rows = engine.compare_data(src, dst, front)
    assert rows[0]["status"] == "different"
    assert rows[0]["differences"][0]["field"] == "lastvalue"


def test_macro_secret_value_is_not_compared():
    engine = ComparisonEngine(None, None)  # type: ignore[arg-type]
    src = SimpleNamespace(hosts=[{"host":"h1","macros":[{"macro":"{$PASSWORD}","type":"1","value":"abc","description":"secret"}]}])
    dst = SimpleNamespace(hosts=[{"host":"h1","macros":[{"macro":"{$PASSWORD}","type":"1","value":"xyz","description":"secret"}]}])
    row = engine.compare_macros(src,dst)[0]
    assert row["status"] == "equal"
    assert row["warning"] is True


def test_template_config_ignores_ids_and_follows_names():
    t1 = {
        "templateid": "1", "host": "T Network", "name": "T Network", "description": "x",
        "templategroups": [{"groupid": "10", "name": "Templates/Network"}],
        "parentTemplates": [{"templateid": "20", "host": "T Base", "name": "T Base"}],
        "tags": [{"tag": "class", "value": "network"}],
        "macros": [{"hostmacroid": "30", "macro": "{$SECRET}", "type": "1", "value": "one", "description": "s"}],
    }
    t2 = {
        "templateid": "999", "host": "T Network", "name": "T Network", "description": "x",
        "templategroups": [{"groupid": "888", "name": "Templates/Network"}],
        "parentTemplates": [{"templateid": "777", "host": "T Base", "name": "T Base"}],
        "tags": [{"tag": "class", "value": "network"}],
        "macros": [{"hostmacroid": "666", "macro": "{$SECRET}", "type": "1", "value": "two", "description": "s"}],
    }
    assert ComparisonEngine._template_config(t1) == ComparisonEngine._template_config(t2)


def test_host_inherited_tags_are_compared_separately():
    engine = ComparisonEngine(None, None)  # type: ignore[arg-type]
    src = SimpleNamespace(hosts=[{"host":"h1","name":"H1","tags":[],"inheritedTags":[{"tag":"class","value":"linux"}]}], items=[], triggers=[])
    dst = SimpleNamespace(hosts=[{"host":"h1","name":"H1","tags":[],"inheritedTags":[{"tag":"class","value":"windows"}]}], items=[], triggers=[])
    rows = engine.compare_tags(src, dst)
    assert len(rows) == 1
    assert rows[0]["status"] == "different"


def test_item_root_template_walks_arbitrary_depth():
    root = {"itemid":"100","hostid":"10","templateid":"0","key_":"metric","hosts":[{"hostid":"10","host":"Template Root"}]}
    level2 = {"itemid":"200","hostid":"20","templateid":"100","key_":"metric","hosts":[{"hostid":"20","host":"Template L2"}]}
    level3 = {"itemid":"300","hostid":"30","templateid":"200","key_":"metric","hosts":[{"hostid":"30","host":"Template L3"}]}
    host_item = {"itemid":"400","hostid":"40","templateid":"300","key_":"metric","hosts":[{"hostid":"40","host":"host-01"}]}
    snap = SimpleNamespace(
        item_lineage_by_id={"100":root,"200":level2,"300":level3,"400":host_item},
        host_by_name={"host-01":{}},
    )
    assert ScopedSnapshot.item_root_template(snap, host_item) == "Template Root"


def test_trigger_root_template_walks_arbitrary_depth():
    root = {"triggerid":"100","templateid":"0","hosts":[{"host":"Template Root"}]}
    middle = {"triggerid":"200","templateid":"100","hosts":[{"host":"Template Middle"}]}
    host_trigger = {"triggerid":"300","templateid":"200","hosts":[{"host":"host-01"}]}
    snap = SimpleNamespace(
        trigger_lineage_by_id={"100":root,"200":middle,"300":host_trigger},
        host_by_name={"host-01":{}},
    )
    assert ScopedSnapshot.trigger_root_template(snap, host_trigger) == "Template Root"


def test_lld_nested_normalization_ignores_ids_and_resolves_template_names():
    src = object.__new__(ScopedSnapshot)
    src.template_reference_name_by_id = {"10":"Template DB"}
    dst = object.__new__(ScopedSnapshot)
    dst.template_reference_name_by_id = {"999":"Template DB"}
    source = {
        "lld_overrideid":"1",
        "name":"DB",
        "filter":{"conditions":[{"lld_override_conditionid":"2","formulaid":"A","macro":"{#DB}","operator":"8","value":"mysql"}]},
        "operations":[{"lld_override_operationid":"3","optemplate":[{"templateid":"10"}]}],
    }
    target = {
        "lld_overrideid":"900",
        "name":"DB",
        "filter":{"conditions":[{"lld_override_conditionid":"901","formulaid":"A","macro":"{#DB}","operator":"8","value":"mysql"}]},
        "operations":[{"lld_override_operationid":"902","optemplate":[{"templateid":"999"}]}],
    }
    sn = src.normalize_lld_nested(source)
    dn = dst.normalize_lld_nested(target)
    assert sn == dn
    assert sn["operations"][0]["optemplate"][0]["template"] == "Template DB"


def test_lld_custom_filter_formula_ids_are_canonicalized():
    snap = object.__new__(ScopedSnapshot)
    snap.template_reference_name_by_id = {}
    source = {
        "evaltype":"3", "formula":"A and B", "eval_formula":"A and B",
        "conditions":[
            {"formulaid":"A","macro":"{#A}","operator":"8","value":"x"},
            {"formulaid":"B","macro":"{#B}","operator":"8","value":"y"},
        ],
    }
    target = {
        "evaltype":"3", "formula":"X and Y", "eval_formula":"X and Y",
        "conditions":[
            {"formulaid":"Y","macro":"{#B}","operator":"8","value":"y"},
            {"formulaid":"X","macro":"{#A}","operator":"8","value":"x"},
        ],
    }
    assert snap.normalize_lld_nested(source) == snap.normalize_lld_nested(target)


def test_lld_config_contains_filter_paths_and_overrides():
    snap = object.__new__(ScopedSnapshot)
    snap.template_reference_name_by_id = {}
    snap.item_key_by_id = lambda _itemid: ""  # type: ignore[method-assign]
    rule = {
        "name":"LLD", "key_":"lld", "type":"2", "status":"0",
        "filter":{"evaltype":"0","conditions":[{"macro":"{#NAME}","operator":"8","value":"^eth"}]},
        "lld_macro_paths":[{"lld_macro":"{#IFNAME}","path":"$.name"}],
        "overrides":[{"name":"Ignore loopback","step":"1","stop":"0","filter":{"evaltype":"0","conditions":[{"macro":"{#IFNAME}","operator":"8","value":"^lo$"}]},"operations":[]}],
        "preprocessing":[], "master_itemid":"0",
    }
    cfg = ComparisonEngine._lld_config(snap, rule)
    assert cfg["filter"]["conditions"][0]["macro"] == "{#NAME}"
    assert cfg["lld_macro_paths"][0]["path"] == "$.name"
    assert cfg["overrides"][0]["name"] == "Ignore loopback"

class _FakeLargeClient:
    def __init__(self, hosts=5):
        self.host_count = hosts
        self.calls = []
    def version(self):
        return "7.0.22"
    def call(self, method, params=None):
        params = params or {}
        self.calls.append((method, params))
        if method == "hostgroup.get":
            return [{"groupid":"1","name":"Network"}]
        if method == "host.get":
            return [{"hostid":str(i),"host":f"h{i}","name":f"H{i}","status":"0","description":"","inventory_mode":"-1"} for i in range(1,self.host_count+1)]
        if method == "item.get":
            return [{"itemid":f"{hid}01","hostid":hid,"templateid":"0","name":"CPU","key_":"cpu","hosts":[{"hostid":hid,"host":f"h{hid}"}]} for hid in params.get("hostids",[])]
        return []


def test_large_section_batches_item_get_by_hostids():
    cli = _FakeLargeClient(hosts=5)
    snap = ScopedSnapshot(cli, ["Network"], True, section="items", batch_size=2)  # type: ignore[arg-type]
    item_calls = [p for m,p in cli.calls if m == "item.get" and "hostids" in p]
    assert len(item_calls) == 3
    assert [len(p["hostids"]) for p in item_calls] == [2,2,1]
    assert len(snap.items) == 5


def test_hosts_section_does_not_load_items_triggers_or_lld():
    cli = _FakeLargeClient(hosts=3)
    ScopedSnapshot(cli, ["Network"], True, section="hosts", batch_size=2)  # type: ignore[arg-type]
    methods = [m for m,_ in cli.calls]
    assert "item.get" not in methods
    assert "trigger.get" not in methods
    assert "discoveryrule.get" not in methods
