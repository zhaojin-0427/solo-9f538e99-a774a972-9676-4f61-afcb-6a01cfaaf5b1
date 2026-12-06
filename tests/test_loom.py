"""接缝计算与流程实测。运行：python3 -I -m pytest -q"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import loomlogic  # noqa: E402
from app import create_app  # noqa: E402


# --- 组织图 ---------------------------------------------------------------

OLD = "0101\n1010\n0100"  # 3 纬 4 列
NEW = "0110\n1000\n1011"
# 接点 j=0：旧纹第 3 纬对 1 2 3 4 列 -> 0,1,0,0 / 0,1,1,0
#   第 4 列旧纹向上 2 格 + 新纹向下 2 格 = 4 格 > 上限 3
# 接点 j=1：旧纹第 1 纬 -> 第 4 列两侧值不同，最大浮长 3 格，合格
# 接点 j=2：旧纹第 2 纬 -> 最大浮长 3 格，合格


def make_client(tmp_path, **overrides):
    db = tmp_path / "test.db"
    app = create_app(
        {"TESTING": True, "DATABASE": str(db), "SECRET_KEY": "test"}
    )
    return app.test_client()


def create_order(client, old=OLD, new=NEW, limit=3, extra=2):
    return client.post(
        "/orders",
        data={
            "old_pattern": old,
            "new_pattern": new,
            "float_limit": str(limit),
            "extra_old_picks": str(extra),
        },
        follow_redirects=False,
    )


def get_order(client, order_id=1):
    body = client.get(f"/orders/{order_id}").get_data(as_text=True)
    assert "换花单" in body
    return body


# --- 计算 -----------------------------------------------------------------


def test_parse_pattern_accepts_spaces_commas_and_runs():
    assert loomlogic.parse_pattern("1 0 1\n0,1,0") == [[1, 0, 1], [0, 1, 0]]
    assert loomlogic.parse_pattern("101\n010") == [[1, 0, 1], [0, 1, 0]]
    with pytest.raises(loomlogic.PatternError):
        loomlogic.parse_pattern("101\n01")
    with pytest.raises(loomlogic.PatternError):
        loomlogic.parse_pattern("102")
    with pytest.raises(loomlogic.PatternError):
        loomlogic.parse_pattern("  \n")


def test_float_limit_counts_both_sides_across_seam():
    old = loomlogic.parse_pattern(OLD)
    new = loomlogic.parse_pattern(NEW)
    j0 = loomlogic.compute_junction(old, new, 3, 0)
    assert j0["old_row_no"] == 3
    assert not j0["qualified"]
    assert j0["failing_columns"][0]["col"] == 4
    assert j0["failing_columns"][0]["float"] == 4
    j1 = loomlogic.compute_junction(old, new, 3, 1)
    assert j1["qualified"]
    assert j1["max_float"] == 3


def test_float_limit_boundary_is_inclusive():
    old = [[0], [1], [0]]
    new = [[0], [1], [0]]
    for limit in (1, 2, 3):
        col = loomlogic.compute_junction(old, new, limit, 0)["columns"][0]
        assert col["float"] == 2
        assert col["within_limit"] is (limit >= 2)


def test_unbounded_column_is_never_qualified():
    old = [[0, 0], [0, 0]]
    new = [[0, 1], [0, 1]]  # 第 1 列整列都是 0
    j = loomlogic.compute_junction(old, new, 10, 0)
    assert j["unbounded"]
    assert not j["qualified"]
    assert j["max_float"] is None


def test_no_junction_reason_names_scope_and_worst_column():
    old = loomlogic.parse_pattern(OLD)
    new = loomlogic.parse_pattern(NEW)
    junctions = loomlogic.compute_junctions(old, new, 1, 1)  # 上限 1，两个接点都不行
    assert all(not c["qualified"] for c in junctions)
    reason = loomlogic.no_junction_reason(junctions, 1, 1)
    assert "上限为 1 格" in reason
    assert "保留" in reason
    assert "第 4 列" in reason or "列" in reason


def test_expected_pick_wraps_by_pattern_height():
    assert loomlogic.expected_pick(3, 0) == 1
    assert loomlogic.expected_pick(3, 2) == 3
    assert loomlogic.expected_pick(3, 3) == 1
    assert loomlogic.previous_pick(3, 0) is None
    assert loomlogic.previous_pick(3, 4) == 1


# --- 建单 -----------------------------------------------------------------


def test_create_order_lists_only_qualified_reachable_junctions(tmp_path):
    client = make_client(tmp_path)
    response = create_order(client)
    assert response.status_code == 303
    body = get_order(client)
    assert "j=1" in body and "j=2" in body
    assert "超限" in body
    assert "已选定接点" in body


def test_create_order_rejects_mismatched_widths(tmp_path):
    client = make_client(tmp_path)
    response = create_order(client, old="101", new="10\n01")
    assert response.status_code == 400
    assert "必须同宽" in response.get_data(as_text=True)


def test_no_junction_order_keeps_old_pattern(tmp_path):
    client = make_client(tmp_path)
    response = create_order(client, old="01\n10", new="11\n00", limit=1, extra=0)
    assert response.status_code == 303
    body = get_order(client)
    assert "无合格接点" in body
    assert "现用旧纹保留" in body
    # 无接点单不提供选点/确认
    assert "确认换花" not in body


# --- 报实织 ---------------------------------------------------------------


def test_report_sequence_advances_and_repeat_does_not(tmp_path):
    client = make_client(tmp_path)
    create_order(client)
    first = client.post(
        "/orders/1/report", data={"pattern": "old", "pick": "1", "seq": "1"}
    )
    assert first.status_code == 303
    again = client.post(
        "/orders/1/report", data={"pattern": "old", "pick": "1", "seq": "1"}
    )
    assert again.status_code == 409
    assert "重复回报" in again.get_data(as_text=True)
    # 重报上一纬号（不带序号）同样不推进
    client.post("/orders/1/report", data={"pattern": "old", "pick": "1", "seq": "2"})
    body = get_order(client)
    assert "旧纹累计实织</dt><dd>1 纬" in body


def test_wrong_pick_does_not_advance(tmp_path):
    client = make_client(tmp_path)
    create_order(client)
    bad = client.post(
        "/orders/1/report", data={"pattern": "old", "pick": "3", "seq": "1"}
    )
    assert bad.status_code == 409
    assert "下一应报第 1 纬" in bad.get_data(as_text=True)
    assert "旧纹累计实织</dt><dd>0 纬" in get_order(client)


def test_new_pattern_cannot_be_reported_before_switch(tmp_path):
    client = make_client(tmp_path)
    create_order(client)
    res = client.post("/orders/1/report", data={"pattern": "new", "pick": "1", "seq": "1"})
    assert res.status_code == 409
    assert "尚未换花" in res.get_data(as_text=True)


# --- 确认换花 -------------------------------------------------------------


def test_confirm_requires_woven_up_to_selected_junction(tmp_path):
    client = make_client(tmp_path)
    create_order(client)
    client.post("/orders/1/select", data={"j": "2"})
    early = client.post("/orders/1/confirm")
    assert early.status_code == 409
    assert "未到所选接点" in early.get_data(as_text=True)

    for seq, pick in ((1, 1), (2, 2)):
        client.post("/orders/1/report", data={"pattern": "old", "pick": str(pick), "seq": str(seq)})
    ok = client.post("/orders/1/confirm")
    assert ok.status_code == 303
    body = get_order(client)
    assert "已换花" in body
    assert "旧纹回报不会推进进度" in body

    old_report = client.post("/orders/1/report", data={"pattern": "old", "pick": "3", "seq": "3"})
    assert old_report.status_code == 409
    new_report = client.post("/orders/1/report", data={"pattern": "new", "pick": "1", "seq": "1"})
    assert new_report.status_code == 303


def test_j0_can_switch_without_extra_old_picks(tmp_path):
    client = make_client(tmp_path)
    create_order(client, limit=4, extra=4)  # 上限放宽后 j=0 合格
    assert client.post("/orders/1/select", data={"j": "0"}).status_code == 303
    res = client.post("/orders/1/confirm")
    assert res.status_code == 303
    body = get_order(client)
    assert "旧纹在 j=0 结束" in body
    assert client.post("/orders/1/report", data={"pattern": "new", "pick": "1", "seq": "1"}).status_code == 303


def test_confirm_without_selection_is_rejected(tmp_path):
    client = make_client(tmp_path)
    create_order(client)
    res = client.post("/orders/1/confirm")
    assert res.status_code == 409
    assert "尚未选定接点" in res.get_data(as_text=True)


def test_unqualified_junction_cannot_be_selected(tmp_path):
    client = make_client(tmp_path)
    create_order(client)  # 上限 3，j=0 超限
    res = client.post("/orders/1/select", data={"j": "0"})
    assert res.status_code == 409
    assert "超限" in res.get_data(as_text=True)


# --- 织过接点 -------------------------------------------------------------


def test_weaving_past_junction_voids_confirmation_and_auto_reselects(tmp_path):
    client = make_client(tmp_path)
    create_order(client)
    client.post("/orders/1/select", data={"j": "1"})
    client.post("/orders/1/report", data={"pattern": "old", "pick": "1", "seq": "1"})
    # 再织一纬（第 2 纬）：织过接点 j=1，应作废并自动另排在限额内
    client.post("/orders/1/report", data={"pattern": "old", "pick": "2", "seq": "2"})
    body = get_order(client)
    assert "原确认作废" in body
    assert "j=2" in body  # 自动另排后的选定接点
    assert "自动另排" in body  # 换花记录时间线保留事件


def test_pause_instruction_and_reselect(tmp_path):
    client = make_client(tmp_path)
    create_order(client)
    client.post("/orders/1/select", data={"j": "2"})
    paused = client.post("/orders/1/pause")
    assert paused.status_code == 303
    body = get_order(client)
    assert "暂停待重选" in body
    assert "限额内尚可接上 j=1、j=2" in body
    # 暂停期间不能确认
    assert client.post("/orders/1/confirm").status_code == 409
    # 重选后恢复
    client.post("/orders/1/select", data={"j": "1"})
    assert "续织中" in get_order(client)


def test_no_qualified_junction_after_crossing_pauses(tmp_path):
    # 上限 3、j=2 是最后一个合格接点；织过第 3 纬后限额内无接点 -> 暂停待重选
    client = make_client(tmp_path)
    create_order(client, limit=3, extra=2)
    client.post("/orders/1/select", data={"j": "2"})
    for seq in (1, 2):
        client.post(
            "/orders/1/report",
            data={"pattern": "old", "pick": str(seq), "seq": str(seq)},
        )
    # 此时恰好到 j=2，可确认；若再织一纬即错过接点
    third = client.post(
        "/orders/1/report", data={"pattern": "old", "pick": "3", "seq": "3"}
    )
    assert third.status_code == 303
    body = get_order(client)
    assert "暂停待重选" in body
    assert "已暂停续织指示" in body
    assert "原限额内已无合格接点可选" in body
    assert "原确认作废" in body
    # 暂停后可在原限额内重选 j=2？不行，已织过；只能选 j>=3，而限额内没有
    res = client.post("/orders/1/select", data={"j": "2"})
    assert res.status_code == 409
    assert "已被织过" in res.get_data(as_text=True)
    # 暂停期间不接受确认
    assert client.post("/orders/1/confirm").status_code == 409


def test_crossing_seam_float_over_limit_is_rejected_at_creation(tmp_path):
    # 两幅各自循环内合格，但 j=0 接缝处第 4 列连成 4 格 > 上限 3
    client = make_client(tmp_path)
    create_order(client)
    body = get_order(client)
    assert "第 4 列" in body
    assert "4 格" in body


# --- 接口细节 -------------------------------------------------------------


def test_health(tmp_path):
    client = make_client(tmp_path)
    assert client.get("/health").get_json() == {"ok": True}
