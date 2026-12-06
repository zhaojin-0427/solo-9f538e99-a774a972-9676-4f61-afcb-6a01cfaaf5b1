"""换花台 Flask 应用：换花单、接缝核对、逐纬实织与确认换花。"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import (
    Flask,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

import loomlogic


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATABASE = BASE_DIR / "data" / "loom.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    old_pattern TEXT NOT NULL,
    new_pattern TEXT NOT NULL,
    old_width INTEGER NOT NULL,
    float_limit INTEGER NOT NULL,
    extra_old_picks INTEGER NOT NULL,
    status TEXT NOT NULL,
    selected_j INTEGER,
    confirmed_j INTEGER,
    old_progress INTEGER NOT NULL DEFAULT 0,
    new_progress INTEGER NOT NULL DEFAULT 0,
    no_junction_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

STATUS_LABELS = {
    "open": "续织中",
    "paused": "暂停待重选",
    "switched": "已换花",
    "no_junction": "无合格接点",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "换花台-本地调试密钥"),
        DATABASE=os.environ.get("DATABASE", str(DEFAULT_DATABASE)),
    )
    if test_config:
        app.config.update(test_config)
    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)

    @app.before_request
    def _before() -> None:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row

    @app.teardown_request
    def _teardown(_exc) -> None:
        db = g.pop("db", None)
        if db is not None:
            db.close()

    with app.app_context():
        with sqlite3.connect(app.config["DATABASE"]) as db:
            db.executescript(SCHEMA)

    def load_order(order_id: int) -> dict | None:
        row = g.db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            return None
        order = dict(row)
        order["old_rows"] = json.loads(order["old_pattern"])
        order["new_rows"] = json.loads(order["new_pattern"])
        order["status_label"] = STATUS_LABELS.get(order["status"], order["status"])
        return order

    def junctions_for(order: dict) -> list[dict]:
        return loomlogic.compute_junctions(
            order["old_rows"],
            order["new_rows"],
            order["float_limit"],
            order["extra_old_picks"],
        )

    def add_event(order_id: int, kind: str, detail: str) -> None:
        g.db.execute(
            "INSERT INTO events (order_id, kind, detail, created_at) VALUES (?, ?, ?, ?)",
            (order_id, kind, detail, now_iso()),
        )

    def begin_write() -> None:
        """写请求先取写锁，避免并发的逐纬回报互相覆盖进度。"""
        g.db.execute("BEGIN IMMEDIATE")

    def detail_context(
        order: dict, error: str | None = None, error_code: int = 400
    ) -> str | tuple[str, int]:
        junctions = junctions_for(order)
        reachable = loomlogic.reachable_qualified(junctions, order["old_progress"])
        events = g.db.execute(
            "SELECT * FROM events WHERE order_id = ? ORDER BY id DESC", (order["id"],)
        ).fetchall()
        old_next = loomlogic.expected_pick(order["old_rows"], order["old_progress"])
        new_next = loomlogic.expected_pick(order["new_rows"], order["new_progress"])
        instruction = loomlogic.instruction_text(order, junctions)
        page = render_template(
            "detail.html",
            order=order,
            junctions=junctions,
            qualified=[c for c in junctions if c["qualified"]],
            reachable=reachable,
            events=events,
            old_next=old_next,
            new_next=new_next,
            instruction=instruction,
            error=error,
            float_text=loomlogic.float_text,
            last_old_pick=loomlogic.previous_pick(
                order["old_rows"], order["old_progress"]
            ),
            last_new_pick=loomlogic.previous_pick(
                order["new_rows"], order["new_progress"]
            ),
        )
        if error is None:
            return page
        return page, error_code

    def reject(order_id: int, message: str, code: int = 409) -> tuple[str, int]:
        order = load_order(order_id)
        if order is None:
            return render_template("error.html", message="换花单不存在"), 404
        return detail_context(order, message, code)

    def commit_and_redirect(order_id: int, message: str, category: str = "ok"):
        g.db.commit()
        flash(message, category)
        return redirect(url_for("order_detail", order_id=order_id), code=303)

    def form_redirect(target: str, message: str, category: str = "ok"):
        """表单成功时用 303 回详情页，浏览器与脚本都不会重复 POST。"""
        flash(message, category)
        return redirect(target, code=303)

    @app.get("/")
    def index():
        rows = g.db.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
        orders = []
        for row in rows:
            item = dict(row)
            item["status_label"] = STATUS_LABELS.get(item["status"], item["status"])
            orders.append(item)
        return render_template("index.html", orders=orders)

    @app.post("/orders")
    def create_order():
        begin_write()
        old_text = request.form.get("old_pattern", "")
        new_text = request.form.get("new_pattern", "")
        try:
            old_rows = loomlogic.parse_pattern(old_text)
            new_rows = loomlogic.parse_pattern(new_text)
            width = loomlogic.validate_same_width(old_rows, new_rows)
            float_limit = int(request.form.get("float_limit", ""))
            extra_old_picks = int(request.form.get("extra_old_picks", ""))
        except (loomlogic.PatternError, ValueError) as exc:
            return render_template("error.html", message=f"换花单未建立：{exc}"), 400
        if float_limit < 1 or float_limit > loomlogic.MAX_ROWS:
            return (
                render_template(
                    "error.html",
                    message=f"经向浮长上限须在 1..{loomlogic.MAX_ROWS} 格之间",
                ),
                400,
            )
        if extra_old_picks < 0 or extra_old_picks > 500:
            return (
                render_template(
                    "error.html", message="申请多织的旧纹纬数须在 0..500 之间"
                ),
                400,
            )
        junctions = loomlogic.compute_junctions(
            old_rows, new_rows, float_limit, extra_old_picks
        )
        qualified = [c for c in junctions if c["qualified"]]
        if qualified:
            status = "open"
            reason = None
        else:
            status = "no_junction"
            reason = loomlogic.no_junction_reason(
                junctions, float_limit, extra_old_picks
            )
        created = now_iso()
        cur = g.db.execute(
            """INSERT INTO orders
               (old_pattern, new_pattern, old_width, float_limit, extra_old_picks,
                status, no_junction_reason, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                json.dumps(old_rows),
                json.dumps(new_rows),
                width,
                float_limit,
                extra_old_picks,
                status,
                reason,
                created,
                created,
            ),
        )
        order_id = cur.lastrowid
        add_event(
            order_id,
            "created",
            f"换花单建立；同宽 {width} 列；浮长上限 {float_limit} 格；"
            f"可多织旧纹 {extra_old_picks} 纬；合格接点 {len(qualified)} 个。",
        )
        if status == "no_junction":
            add_event(order_id, "no_junction", reason or "")
        g.db.commit()
        flash("换花单已建立。", "ok")
        return redirect(url_for("order_detail", order_id=order_id), code=303)

    @app.get("/orders/<int:order_id>")
    def order_detail(order_id: int):
        order = load_order(order_id)
        if order is None:
            return render_template("error.html", message="换花单不存在"), 404
        return detail_context(order)

    @app.post("/orders/<int:order_id>/select")
    def select_junction(order_id: int):
        begin_write()
        order = load_order(order_id)
        if order is None:
            return render_template("error.html", message="换花单不存在"), 404
        if order["status"] not in ("open", "paused"):
            return reject(order_id, f"{order['status_label']}状态不能选择接点。")
        raw = request.form.get("j", "")
        try:
            j = int(raw)
        except ValueError:
            return reject(order_id, "接点编号不合法。", 400)
        junctions = junctions_for(order)
        match = next((c for c in junctions if c["j"] == j), None)
        if match is None:
            return reject(order_id, "接点不在本单申请范围内。", 400)
        if not match["qualified"]:
            return reject(order_id, f"接点 j={j} 跨接缝浮长超限，不能选定。")
        if j < order["old_progress"]:
            return reject(
                order_id,
                f"已实织旧纹 {order['old_progress']} 纬，接点 j={j} 已被织过，不能回选。",
            )
        previous_status = order["status"]
        g.db.execute(
            "UPDATE orders SET selected_j = ?, status = 'open', updated_at = ? WHERE id = ?",
            (j, now_iso(), order_id),
        )
        add_event(
            order_id,
            "selected",
            f"选定接点 j={j}（接缝前旧纹第 {match['old_row_no']} 纬）；"
            f"状态由 {STATUS_LABELS[previous_status]} 改为续织中。",
        )
        g.db.commit()
        if j == order["old_progress"]:
            flash(f"所选接点 j={j} 与已实织旧纹纬数相同，可以确认换花。", "ok")
        else:
            flash(f"已选定接点 j={j}，请继续旧纹至该接点。", "ok")
        return redirect(url_for("order_detail", order_id=order_id), code=303)

    @app.post("/orders/<int:order_id>/pause")
    def pause_instruction(order_id: int):
        begin_write()
        order = load_order(order_id)
        if order is None:
            return render_template("error.html", message="换花单不存在"), 404
        if order["status"] != "open":
            return reject(order_id, f"{order['status_label']}状态不能暂停续织指示。")
        g.db.execute(
            "UPDATE orders SET status = 'paused', selected_j = NULL, updated_at = ? WHERE id = ?",
            (now_iso(), order_id),
        )
        add_event(
            order_id,
            "paused",
            f"暂停续织指示；已实织旧纹 {order['old_progress']} 纬，"
            "等待织工重选合格接点。",
        )
        return commit_and_redirect(order_id, "已暂停续织指示，等待重选接点。")

    @app.post("/orders/<int:order_id>/report")
    def report_pick(order_id: int):
        begin_write()
        order = load_order(order_id)
        if order is None:
            return render_template("error.html", message="换花单不存在"), 404
        pattern = request.form.get("pattern", "")
        raw_pick = request.form.get("pick", "")
        raw_seq = request.form.get("seq", "")
        if pattern not in ("old", "new"):
            return reject(order_id, "请按纹样报实织：可选旧纹或新纹。", 400)
        try:
            pick = int(raw_pick)
        except ValueError:
            return reject(order_id, "纬号不合法。", 400)
        seq: int | None = None
        if raw_seq.strip():
            try:
                seq = int(raw_seq)
            except ValueError:
                return reject(order_id, "实织序号不合法。", 400)

        status = order["status"]
        if pattern == "old":
            if status == "switched":
                return reject(
                    order_id,
                    "已切换为新纹，旧纹回报不能推进进度。",
                )
            rows = order["old_rows"]
            progress = order["old_progress"]
            expected_seq = progress + 1
        else:
            if status != "switched":
                return reject(order_id, "尚未换花，不能报新纹实织。")
            rows = order["new_rows"]
            progress = order["new_progress"]
            expected_seq = progress + 1

        expected = loomlogic.expected_pick(rows, progress)
        previous = loomlogic.previous_pick(rows, progress)
        label = "旧纹" if pattern == "old" else "新纹"

        if seq is not None:
            if seq < expected_seq:
                return reject(
                    order_id,
                    f"{label}实织序号 {seq} 为重复回报（已记录 {progress} 纬），不推进进度。",
                )
            if seq > expected_seq:
                return reject(
                    order_id,
                    f"{label}实织序号 {seq} 超前，当前应报第 {expected_seq} 次实织；不推进进度。",
                )
        if pick != expected:
            if previous is not None and pick == previous:
                return reject(
                    order_id,
                    f"{label}第 {pick} 纬为重报，不推进进度。下一应报第 {expected} 纬。",
                )
            return reject(
                order_id,
                f"{label}第 {pick} 纬与下一应报第 {expected} 纬不符，不推进进度。",
            )

        if pattern == "old":
            new_progress = order["old_progress"] + 1
            g.db.execute(
                "UPDATE orders SET old_progress = ?, updated_at = ? WHERE id = ?",
                (new_progress, now_iso(), order_id),
            )
            add_event(order_id, "reported", f"旧纹第 {expected} 纬实织已报；旧纹累计 {new_progress} 纬。")
            if order["status"] == "open" and order["selected_j"] is not None:
                selected = order["selected_j"]
                if new_progress > selected:
                    g.db.execute(
                        "UPDATE orders SET selected_j = NULL, updated_at = ? WHERE id = ?",
                        (now_iso(), order_id),
                    )
                    add_event(
                        order_id,
                        "voided",
                        f"已织过接点 j={selected}（旧纹累计 {new_progress} 纬），原确认作废。",
                    )
                    junctions = junctions_for(order)
                    after = loomlogic.reachable_qualified(junctions, new_progress)
                    if after:
                        chosen = after[0]
                        g.db.execute(
                            "UPDATE orders SET selected_j = ?, status = 'open', updated_at = ? WHERE id = ?",
                            (chosen["j"], now_iso(), order_id),
                        )
                        add_event(
                            order_id,
                            "auto_reselected",
                            f"在原限额内自动另排：j={chosen['j']}"
                            f"（接缝前旧纹第 {chosen['old_row_no']} 纬），"
                            f"旧纹累计 {new_progress} 纬，继续续织。",
                        )
                        return commit_and_redirect(
                            order_id,
                            f"已织过 j={selected}，原确认作废；自动另排接点 j={chosen['j']}，请继续续织。",
                            "warn",
                        )
                    g.db.execute(
                        "UPDATE orders SET status = 'paused', updated_at = ? WHERE id = ?",
                        (now_iso(), order_id),
                    )
                    add_event(
                        order_id,
                        "paused",
                        f"已织过 j={selected}，原限额内没有不早于旧纹第 {new_progress} 纬的合格接点；"
                        "暂停续织指示，等待织工重选。",
                    )
                    return commit_and_redirect(
                        order_id,
                        f"已织过 j={selected}，原确认作废；原限额内无后续合格接点，已暂停续织指示。",
                        "warn",
                    )
                elif new_progress == selected:
                    add_event(
                        order_id,
                        "reached",
                        f"旧纹实织已到接点 j={selected}，等待确认换花。",
                    )
            g.db.commit()
            flash(f"旧纹第 {expected} 纬实织已记录。", "ok")
            return redirect(url_for("order_detail", order_id=order_id), code=303)

        new_progress = order["new_progress"] + 1
        g.db.execute(
            "UPDATE orders SET new_progress = ?, updated_at = ? WHERE id = ?",
            (new_progress, now_iso(), order_id),
        )
        add_event(
            order_id,
            "reported",
            f"新纹第 {expected} 纬实织已报；新纹累计 {new_progress} 纬。",
        )
        g.db.commit()
        flash(f"新纹第 {expected} 纬实织已记录。", "ok")
        return redirect(url_for("order_detail", order_id=order_id), code=303)

    @app.post("/orders/<int:order_id>/confirm")
    def confirm_switch(order_id: int):
        begin_write()
        order = load_order(order_id)
        if order is None:
            return render_template("error.html", message="换花单不存在"), 404
        if order["status"] != "open":
            return reject(order_id, f"{order['status_label']}状态不能确认换花。")
        selected = order["selected_j"]
        if selected is None:
            return reject(order_id, "尚未选定接点，不能确认换花。")
        if order["old_progress"] < selected:
            return reject(
                order_id,
                f"旧纹只实织到 {order['old_progress']} 纬，未到所选接点 j={selected}，不能确认换花。",
            )
        if order["old_progress"] > selected:
            return reject(
                order_id,
                f"旧纹已实织 {order['old_progress']} 纬，织过所选接点 j={selected}，不能确认。",
            )
        g.db.execute(
            """UPDATE orders
               SET status = 'switched', confirmed_j = ?, selected_j = NULL,
                   new_progress = 0, updated_at = ?
               WHERE id = ?""",
            (selected, now_iso(), order_id),
        )
        add_event(
            order_id,
            "switched",
            f"实织到接点 j={selected}，确认换花；新纹从首纬接上，旧纹累计 {selected} 纬。",
        )
        return commit_and_redirect(
            order_id,
            f"已确认换花：旧纹在 j={selected} 结束，新纹从首纬接上。",
        )

    @app.get("/health")
    def health():
        return {"ok": True}

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port)
