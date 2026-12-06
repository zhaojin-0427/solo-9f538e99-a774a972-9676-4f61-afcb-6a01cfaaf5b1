"""换花接缝计算：二值循环组织图、经向浮长与候选接点。

约定
----
* 组织图每行是一纬，每列是一根经纱；格值 0/1 表示该经纱在该纬的开口状态。
* 同列相邻（上下，含跨循环回绕）同值格连成一段，即该经纱的浮长。
* 接缝位于“旧纹最后一纬”和“新纹第一纬”之间。只有接缝两侧的值相同，
  两段才连成一条跨接缝浮长。
* 申请换花时旧纹正处于循环边界（下一纬为旧纹第 1 纬）。候选接点编号
  j = 本单内实际续织的旧纹纬数，j 取 0..extra_old_picks。j=0 表示不再
  续织旧纹，直接接上新纹；此时接缝前的旧纹末纬是上一循环的第 old_rows 纬。
"""

from __future__ import annotations

from typing import Any

MAX_ROWS = 1000
MAX_COLS = 1000
MAX_CELLS = 400_000


class PatternError(ValueError):
    """组织图或接缝参数不合法。"""


def parse_pattern(text: str) -> list[list[int]]:
    """解析二值组织图。

    支持空格/制表符/逗号分隔，也支持整行写成 "10101"。每个非空行是一纬。
    """
    if not text or not text.strip():
        raise PatternError("组织图不能为空")
    rows: list[list[int]] = []
    for line_no, raw in enumerate(text.strip().splitlines(), start=1):
        cleaned = raw.replace(",", " ").replace("\t", " ").strip()
        if not cleaned:
            raise PatternError(f"第 {line_no} 行为空，请按纬逐行录入")
        tokens = cleaned.split()
        if len(tokens) == 1 and len(tokens[0]) > 1:
            token = tokens[0]
            if all(ch in "01" for ch in token):
                tokens = list(token)
        for token in tokens:
            if token not in ("0", "1"):
                raise PatternError(
                    f"第 {line_no} 行含有非法格值 {token!r}，只允许 0/1"
                )
        rows.append([int(token) for token in tokens])
        if len(rows) > MAX_ROWS:
            raise PatternError(f"组织图超过 {MAX_ROWS} 纬上限")
    width = len(rows[0])
    if width == 0:
        raise PatternError("组织图不能为空")
    if width > MAX_COLS:
        raise PatternError(f"组织图超过 {MAX_COLS} 列上限")
    for line_no, row in enumerate(rows, start=1):
        if len(row) != width:
            raise PatternError(
                f"第 {line_no} 行有 {len(row)} 格，与其他行的 {width} 格不一致"
            )
    if len(rows) * width > MAX_CELLS:
        raise PatternError(f"组织图总格数超过 {MAX_CELLS} 上限")
    return rows


def validate_same_width(old_rows: list[list[int]], new_rows: list[list[int]]) -> int:
    if len(old_rows[0]) != len(new_rows[0]):
        raise PatternError(
            f"旧纹宽 {len(old_rows[0])} 列、新纹宽 {len(new_rows[0])} 列，必须同宽"
        )
    return len(old_rows[0])


def _run_up(rows: list[list[int]], col: int, start: int) -> tuple[int, bool]:
    """从 start 向上（行号减小，循环回绕）数同值连续格。

    返回 (格数, 是否整列同值)。整列同值时，浮长向上无法在一循环内结束。
    """
    height = len(rows)
    value = rows[start][col]
    count = 0
    for step in range(height):
        row = (start - step) % height
        if rows[row][col] != value:
            return count, False
        count += 1
    return count, True


def _run_down(rows: list[list[int]], col: int, start: int) -> tuple[int, bool]:
    """从 start 向下（行号增加，循环回绕）数同值连续格。"""
    height = len(rows)
    value = rows[start][col]
    count = 0
    for step in range(height):
        row = (start + step) % height
        if rows[row][col] != value:
            return count, False
        count += 1
    return count, True


def _pick_label(old_rows: list[list[int]], j: int) -> tuple[int, int]:
    """候选接点 j 的旧纹末纬：返回 (0 基行号, 1 基纬号)。"""
    height = len(old_rows)
    row_index = (j - 1) % height if j != 0 else height - 1
    return row_index, row_index + 1


def compute_junction(
    old_rows: list[list[int]],
    new_rows: list[list[int]],
    float_limit: int,
    j: int,
) -> dict[str, Any]:
    """计算接点 j 的逐列跨接缝同值格数。"""
    old_row_index, old_row_no = _pick_label(old_rows, j)
    width = len(old_rows[0])
    columns: list[dict[str, Any]] = []
    unbounded = False
    for col in range(width):
        ov = old_rows[old_row_index][col]
        nv = new_rows[0][col]
        up, up_unbounded = _run_up(old_rows, col, old_row_index)
        down, down_unbounded = _run_down(new_rows, col, 0)
        if ov == nv:
            seam_same = True
            float_len: int | None = up + down
            col_unbounded = up_unbounded or down_unbounded
            within = not col_unbounded and float_len <= float_limit
        else:
            seam_same = False
            float_len = 0
            col_unbounded = False
            within = True  # 接缝两侧不同值，不形成跨接缝浮长
        if col_unbounded:
            unbounded = True
        columns.append(
            {
                "col": col + 1,
                "old_value": ov,
                "new_value": nv,
                "old_run": up,
                "new_run": down,
                "seam_same": seam_same,
                "float": float_len,
                "unbounded": col_unbounded,
                "within_limit": within,
            }
        )
    failing = [c for c in columns if not c["within_limit"]]
    return {
        "j": j,
        "old_row_index": old_row_index,
        "old_row_no": old_row_no,
        "is_immediate": j == 0,
        "columns": columns,
        "failing_columns": failing,
        "unbounded": unbounded,
        "qualified": not failing,
        "max_float": None if unbounded else max((c["float"] or 0) for c in columns),
    }


def compute_junctions(
    old_rows: list[list[int]],
    new_rows: list[list[int]],
    float_limit: int,
    extra_old_picks: int,
) -> list[dict[str, Any]]:
    """列出 j=0..extra_old_picks 的全部候选接点（含不合格项及逐列明细）。"""
    return [
        compute_junction(old_rows, new_rows, float_limit, j)
        for j in range(extra_old_picks + 1)
    ]


def float_text(column: dict[str, Any]) -> str:
    if column["unbounded"]:
        return "整列同值，浮长无界"
    return f"{column['float']} 格"


def _badness(candidate: dict[str, Any]) -> tuple[int, float]:
    """不合格候选的接近程度：失败列少者为先，其次浮长短者为先。"""
    unbounded_cols = sum(1 for c in candidate["failing_columns"] if c["unbounded"])
    finite_max = max(
        (c["float"] for c in candidate["failing_columns"] if not c["unbounded"]),
        default=0,
    )
    return (len(candidate["failing_columns"]) + unbounded_cols, float("inf") if unbounded_cols else finite_max)


def no_junction_reason(
    junctions: list[dict[str, Any]], float_limit: int, extra_old_picks: int
) -> str:
    """给出无合格接点的可核对原因。"""
    bad = [c for c in junctions if not c["qualified"]]
    if not bad:
        raise ValueError("没有不合格接点，不应生成无接点原因")
    nearest = min(bad, key=_badness)
    worst = max(
        nearest["failing_columns"],
        key=lambda c: (c["unbounded"], c["float"] or 0),
    )
    scope = (
        "不再多织旧纹的唯一候选接点"
        if extra_old_picks == 0
        else f"最多再续织 {extra_old_picks} 纬旧纹的 {len(junctions)} 个候选接点"
    )
    return (
        f"经向浮长上限为 {float_limit} 格；{scope}均超限。"
        f"最接近的接点 j={nearest['j']}（接缝前旧纹第 {nearest['old_row_no']} 纬）"
        f"在第 {worst['col']} 列跨接缝连续同值 {float_text(worst)}，"
        f"超过上限；现用旧纹保留。"
    )


def _height(pattern_rows: int | list[list[int]]) -> int:
    return pattern_rows if isinstance(pattern_rows, int) else len(pattern_rows)


def expected_pick(pattern_rows: int | list[list[int]], progress: int) -> int:
    """按循环组织图的纬号，返回下一应报的 1 基纬号。"""
    return progress % _height(pattern_rows) + 1


def previous_pick(pattern_rows: int | list[list[int]], progress: int) -> int | None:
    if progress == 0:
        return None
    return (progress - 1) % _height(pattern_rows) + 1


def reachable_qualified(
    junctions: list[dict[str, Any]], old_progress: int
) -> list[dict[str, Any]]:
    """仍可接上的合格接点：j 不得早于已实织旧纹纬数。"""
    return [c for c in junctions if c["qualified"] and c["j"] >= old_progress]


def instruction_text(order: dict[str, Any], junctions: list[dict[str, Any]]) -> str:
    """按当前状态生成织机旁的续织指示。"""
    status = order["status"]
    if status == "switched":
        nxt = expected_pick(order["new_rows"], order["new_progress"])
        return f"已换花，现用新纹；新纹从首纬接上，下一应报第 {nxt} 纬。"
    if status == "no_junction":
        return f"无合格接点，保留现用旧纹：{order.get('no_junction_reason') or ''}"
    if status == "paused":
        remaining = reachable_qualified(junctions, order["old_progress"])
        if remaining:
            labels = "、".join(f"j={c['j']}" for c in remaining)
            return (
                f"已暂停续织指示；已实织旧纹 {order['old_progress']} 纬，"
                f"限额内尚可接上 {labels}，等织工重选后继续。"
            )
        return (
            f"已暂停续织指示；已实织旧纹 {order['old_progress']} 纬，"
            "原限额内已无合格接点可选，现用旧纹不能换花，请核对申请限额。"
        )
    old_next = expected_pick(order["old_rows"], order["old_progress"])
    selected = order.get("selected_j")
    if selected is None:
        return f"现用旧纹照序续织，下一应报第 {old_next} 纬；请核对后选定接点。"
    if order["old_progress"] < selected:
        return (
            f"继续旧纹至接点 j={selected}（当前已实织 {order['old_progress']} 纬，"
            f"下一应报第 {old_next} 纬）；到接点后才能确认换花。"
        )
    return f"已实织到接点 j={selected}，可以确认换花。"


STATUS_LABELS = {
    "open": "续织中",
    "paused": "暂停待重选",
    "switched": "已换花",
    "no_junction": "无合格接点",
}
