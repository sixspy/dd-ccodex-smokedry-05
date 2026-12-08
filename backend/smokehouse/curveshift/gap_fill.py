"""smokedry-05（第 5 刀）：曲线断点禁用班末均值填平入库。

两条处置路线，口径不许混用：

- 甲路径（主链路，``shift-mean`` / ``jia-mean-attempt``）：班末均值只是
  只读统计，永远不能当成补测正式点写进曲线册。对同一断点发起均值填洞时，
  断点空桩、尝试审计、均值正式点、互斥牌占用被放进同一个即时事务，
  规则判定违规即整笔撤销（rollback），曲线册不增加补点，空桩原样开着。
  主链路先联查影子匣：空桩缺失则停；影子匣已有在途草案或已升正则不硬填。

- 乙路径（``yi-draft`` / ``yi-measure`` / ``yi-promote``）：补测值先以
  草案放进影子匣 ``curve_gap_drafts``，对账与正式曲线读取都不计入；
  补测到手后 ``yi-promote`` 在互斥牌保护的单个事务里原子升正：
  写 ``curve_points`` 正式点、草案转 promoted、空桩转 promoted、牌落 done。

同一断点只有一块互斥牌 ``gap_fill_tokens``（种子挂在空桩上，初始 free）。
并发双请求由 ``BEGIN IMMEDIATE`` + 牌状态条件更新 +
``curve_points`` 部分唯一索引三层保证：曲线册在该拍至多一个正式补点。
"""

import sqlite3
import secrets

from backend.smokehouse.calc import shift_mean
from backend.smokehouse.clock import now_text
from backend.smokehouse.curves import cadence_minutes, find_gaps, official_points
from backend.smokehouse.lookup import Missing, require_run
from backend.smokehouse.pending import pack
from backend.smokehouse.vocab import PROBE_MAIN

CUT_NO = 5
TITLE = "曲线断点禁用班末均值填平入库"
PATH = "/api/smoke/curveshift/gap-fill/shift-mean"

ROUTE_JIA = "jia_mean"
ROUTE_YI = "yi_shadow"
ROUTE_YI_PROMOTE = "yi_promote"

# 读数量程，和第 1 刀门磁落库的口径一致
DENSITY_MIN, DENSITY_MAX = 0.0, 80.0
HUMIDITY_MIN, HUMIDITY_MAX = 0.0, 100.0


class GapConflict(Exception):
    """并发争用导致的冲突，路由转 409。"""


# ---------------------------------------------------------------------------
# 读取 / 对账看板
# ---------------------------------------------------------------------------

def _draft_dict(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["on_official_curve"] = item["status"] == "promoted"
    return item


def _find_stake(conn, run_code: str, beat_no: int | None = None):
    if beat_no is not None:
        return conn.execute(
            "SELECT * FROM curve_gap_stakes WHERE run_code = ? AND beat_no = ?",
            (run_code, int(beat_no)),
        ).fetchone()
    rows = conn.execute(
        "SELECT * FROM curve_gap_stakes WHERE run_code = ? ORDER BY beat_no",
        (run_code,),
    ).fetchall()
    if len(rows) == 1:
        return rows[0]
    if not rows:
        return None
    # 一个房次多处断点时，必须显式指定第几拍
    raise Missing(f"房次{run_code}有{len(rows)}处断点空桩，请指定 beat_no")


def _drafts_for_stake(conn, run_code: str, beat_no: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT * FROM curve_gap_drafts
        WHERE run_code = ? AND beat_no = ?
        ORDER BY id
        """,
        (run_code, int(beat_no)),
    ).fetchall()
    return [_draft_dict(row) for row in rows]


def _official_point_at(conn, run_code: str, sampled_at: str):
    return conn.execute(
        """
        SELECT * FROM curve_points
        WHERE run_code = ? AND sampled_at = ? AND probe_id = ? AND official = 1
        """,
        (run_code, sampled_at, PROBE_MAIN),
    ).fetchone()


def _token_for_stake(conn, run_code: str, beat_no: int):
    return conn.execute(
        "SELECT * FROM gap_fill_tokens WHERE run_code = ? AND beat_no = ?",
        (run_code, int(beat_no)),
    ).fetchone()


def gap_board(conn, run_code: str) -> dict:
    """断点侧栏 / 对账口径：空桩、曲线册正式点、影子匣草案、互斥牌四账并读。"""
    require_run(conn, run_code)
    stakes = conn.execute(
        "SELECT * FROM curve_gap_stakes WHERE run_code = ? ORDER BY beat_no",
        (run_code,),
    ).fetchall()

    gaps = []
    for stake in stakes:
        point = _official_point_at(conn, run_code, stake["sampled_at"])
        drafts = _drafts_for_stake(conn, run_code, stake["beat_no"])
        token = _token_for_stake(conn, run_code, stake["beat_no"])
        promoted = [d for d in drafts if d["status"] == "promoted"]
        reconciled = point is not None and stake["state"] == "promoted" and bool(promoted)
        gaps.append(
            {
                "run_code": run_code,
                "beat_no": stake["beat_no"],
                "sampled_at": stake["sampled_at"],
                "cadence_minutes": stake["cadence_minutes"],
                "state": stake["state"],
                "route": stake["route"],
                "stake": dict(stake),
                "official_point": dict(point) if point is not None else None,
                "drafts": drafts,
                "token": dict(token) if token is not None else None,
                "reconciled": bool(reconciled),
            }
        )

    official_count = conn.execute(
        "SELECT COUNT(*) FROM curve_points WHERE run_code = ? AND official = 1 AND probe_id = ?",
        (run_code, PROBE_MAIN),
    ).fetchone()[0]
    draft_rows = conn.execute(
        "SELECT * FROM curve_gap_drafts WHERE run_code = ? ORDER BY id",
        (run_code,),
    ).fetchall()
    token_rows = conn.execute(
        "SELECT * FROM gap_fill_tokens WHERE run_code = ? ORDER BY beat_no",
        (run_code,),
    ).fetchall()
    return {
        "run_code": run_code,
        "gaps": gaps,
        "curve_book": {
            "official_point_count": int(official_count),
            "gap_times": [g["sampled_at"] for g in gaps if g["official_point"] is None],
        },
        "shadow_box": {
            "draft_count": len(draft_rows),
            "promoted_count": sum(1 for row in draft_rows if row["status"] == "promoted"),
            "drafts": [_draft_dict(row) for row in draft_rows],
        },
        "mutex": [dict(row) for row in token_rows],
    }


# ---------------------------------------------------------------------------
# 旧空桩契约：POST /shift-mean 仍只预览、不写库（既有测试与前端按钮依赖）
# ---------------------------------------------------------------------------

def fill_shift_mean(conn, run_code: str, *, operator: str) -> dict:
    run = require_run(conn, run_code)
    points = official_points(conn, run_code)
    gaps = find_gaps(points)
    mean = shift_mean(points)
    if not points:
        text = f"房次{run_code}没有正式曲线点，班末均值无处可填"
    elif gaps:
        text = f"房次{run_code}有{len(gaps)}处断点，禁用班末均值填平入库；第九拍空桩与影子匣请走断点侧栏"
    else:
        text = f"房次{run_code}曲线连续，班末均值填平写入仍未实现"
    observation = {
        "operator": operator,
        "gap_count": len(gaps),
        "gaps": gaps,
        "cadence_minutes": cadence_minutes(points),
        "shift_mean": mean,
    }
    try:
        observation["gap_board"] = gap_board(conn, run_code)
    except Missing:
        pass
    return pack(
        CUT_NO,
        TITLE,
        text,
        observation,
        {
            "would_insert": bool(gaps and mean),
            "density": None if mean is None else mean["density"],
            "humidity": None if mean is None else mean["humidity"],
            "applied": False,
            "rule": "班末均值禁止填平入库；均值尝试走 jia-mean-attempt 整笔撤销",
        },
    )


# ---------------------------------------------------------------------------
# 共用小工具
# ---------------------------------------------------------------------------

def _validate_reading(density, humidity) -> str | None:
    if density is None or humidity is None:
        return "补测烟密度和湿度必须同时到手"
    if not (DENSITY_MIN <= float(density) <= DENSITY_MAX):
        return f"烟密度越出熏房量程（{DENSITY_MIN}~{DENSITY_MAX}）"
    if not (HUMIDITY_MIN <= float(humidity) <= HUMIDITY_MAX):
        return f"湿度越出熏房量程（{HUMIDITY_MIN}~{HUMIDITY_MAX}）"
    return None


def _result(route: str, decision: str, text: str, **extra) -> dict:
    # 对外响应统一用工单口径的甲/乙路线标签；库内 holder_route/route 保留细码
    public_route = {"jia_mean": "jia", "yi_shadow": "yi", "yi_promote": "yi"}.get(route, route)
    body = {
        "route": public_route,
        "route_code": route,
        "decision": decision,
        "text": text,
        "ok": decision in {"promoted", "draft_created", "measured", "draft_exists"},
    }
    body.update(extra)
    return body


def _claim_free_token(conn, stake: sqlite3.Row, route: str, request_id: str | None) -> tuple[bool, sqlite3.Row | None]:
    """在已开启的 IMMEDIATE 事务内把牌从 free 条件置为 held。"""
    cur = conn.execute(
        """
        UPDATE gap_fill_tokens
        SET state = 'held', holder_route = ?, holder_request = ?, acquired_at = ?,
            outcome = NULL, released_at = NULL
        WHERE run_code = ? AND beat_no = ? AND state = 'free'
        """,
        (route, request_id, now_text(), stake["run_code"], stake["beat_no"]),
    )
    token = _token_for_stake(conn, stake["run_code"], stake["beat_no"])
    return cur.rowcount == 1, token


# ---------------------------------------------------------------------------
# 甲路径：班末均值填洞 → 整笔撤销
# ---------------------------------------------------------------------------

def attempt_jia_mean(
    conn,
    run_code: str,
    beat_no: int | None = None,
    *,
    request_id: str | None = None,
    operator: str = "",
) -> dict:
    require_run(conn, run_code)
    stake = _find_stake(conn, run_code, beat_no)
    if stake is None:
        return _result(
            ROUTE_JIA,
            "stake_missing",
            f"房次{run_code}没有断点空桩，按口径停手，不自行造桩、不用均值填洞",
            stopped=True,
            wrote=False,
            run_code=run_code,
        )

    points = official_points(conn, run_code)
    mean = shift_mean(points)
    if mean is None:
        return _result(
            ROUTE_JIA,
            "no_official_points",
            f"房次{run_code}没有正式曲线点，班末均值无从算起，停手",
            stopped=True,
            wrote=False,
            run_code=run_code,
            beat_no=stake["beat_no"],
        )

    # 事务前联查影子匣（事务内还会在写锁下复核一次）
    pre_drafts = _drafts_for_stake(conn, run_code, stake["beat_no"])
    pre_active = [d for d in pre_drafts if d["status"] == "draft"]
    if pre_active:
        draft = pre_active[0]
        return _result(
            ROUTE_JIA,
            "shadow_draft_in_flight",
            f"断点第{stake['beat_no']}拍的影子匣草案{draft['draft_code']}在途，"
            "补点只走乙路线升正，甲路径不再用班末均值填同一空档",
            stopped=True,
            wrote=False,
            run_code=run_code,
            beat_no=stake["beat_no"],
            sampled_at=stake["sampled_at"],
            draft_code=draft["draft_code"],
            shadow_drafts=pre_drafts,
        )

    # 关键区：立即拿写锁，并发的另一个请求会在这里排队
    conn.execute("BEGIN IMMEDIATE")
    try:
        stake = _find_stake(conn, run_code, stake["beat_no"])
        if stake is None:
            conn.rollback()
            return _result(ROUTE_JIA, "stake_missing", "断点空桩在事务内消失，停手", stopped=True, wrote=False)

        existing_point = _official_point_at(conn, run_code, stake["sampled_at"])
        live_drafts = _drafts_for_stake(conn, run_code, stake["beat_no"])
        if existing_point is not None or stake["state"] == "promoted" or any(
            d["status"] == "promoted" for d in live_drafts
        ):
            conn.rollback()
            return _result(
                ROUTE_JIA,
                "already_resolved",
                f"第{stake['beat_no']}拍已经有正式补点，甲路径不再填",
                stopped=True,
                wrote=False,
                run_code=run_code,
                beat_no=stake["beat_no"],
                official_point=dict(existing_point) if existing_point is not None else None,
            )
        active = [d for d in live_drafts if d["status"] == "draft"]
        if active:
            conn.rollback()
            return _result(
                ROUTE_JIA,
                "shadow_draft_in_flight",
                f"影子匣草案{active[0]['draft_code']}已在途，两路不混用，甲路径退出",
                stopped=True,
                wrote=False,
                run_code=run_code,
                beat_no=stake["beat_no"],
                draft_code=active[0]["draft_code"],
            )

        acquired, token = _claim_free_token(conn, stake, ROUTE_JIA, request_id)
        if not acquired:
            conn.rollback()
            state = token["state"] if token is not None else "unknown"
            decision = "token_busy" if state == "held" else "already_resolved"
            return _result(
                ROUTE_JIA,
                decision,
                f"互斥牌在第{stake['beat_no']}拍处于{state}，甲路径抢不到牌，停手",
                stopped=True,
                wrote=False,
                token=dict(token) if token is not None else None,
            )

        attempted = {
            "sampled_at": stake["sampled_at"],
            "density": mean["density"],
            "humidity": mean["humidity"],
            "source": "shift_mean",
            "samples": mean["samples"],
        }
        # 违规整笔：先把「均值补成正式点」的全套写入做进同一事务
        conn.execute(
            """
            INSERT INTO gap_fill_attempts (
              run_code, beat_no, route, sampled_at, density, humidity,
              decision, operator, request_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'mean_fill_forbidden', ?, ?, ?)
            """,
            (
                run_code,
                stake["beat_no"],
                ROUTE_JIA,
                stake["sampled_at"],
                mean["density"],
                mean["humidity"],
                operator,
                request_id,
                now_text(),
            ),
        )
        conn.execute(
            """
            INSERT INTO curve_points (run_code, sampled_at, density, humidity, probe_id, official)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (run_code, stake["sampled_at"], mean["density"], mean["humidity"], PROBE_MAIN),
        )
        conn.execute(
            "UPDATE curve_gap_stakes SET state = 'mean_attempt' WHERE id = ?",
            (stake["id"],),
        )
        # 规则判定：班末均值不是补测，禁止入库 → 整笔撤销（含牌占用）
        conn.rollback()
        token_after = _token_for_stake(conn, run_code, stake["beat_no"])
        return _result(
            ROUTE_JIA,
            "mean_fill_rolled_back",
            f"房次{run_code}第{stake['beat_no']}拍空档若用班末均值 "
            f"{mean['density']}/{mean['humidity']} 填平并记正式点，整笔已撤销；"
            "曲线册不增加补点，断点空桩仍开放",
            rolled_back=True,
            wrote=False,
            run_code=run_code,
            beat_no=stake["beat_no"],
            sampled_at=stake["sampled_at"],
            shift_mean=mean,
            attempted=attempted,
            token=dict(token_after) if token_after is not None else None,
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise GapConflict(f"第{beat_no or 9}拍并发写入冲突：{exc}") from exc


# ---------------------------------------------------------------------------
# 乙路径：影子匣草案 → 补测登记 → 原子升正
# ---------------------------------------------------------------------------

def create_yi_draft(
    conn,
    run_code: str,
    beat_no: int | None = None,
    density: float | None = None,
    humidity: float | None = None,
    measured_at: str | None = None,
    *,
    operator: str = "",
    request_id: str | None = None,
) -> dict:
    require_run(conn, run_code)
    stake = _find_stake(conn, run_code, beat_no)
    if stake is None:
        return _result(
            ROUTE_YI,
            "stake_missing",
            f"房次{run_code}没有断点空桩，影子匣不立补点草案，停手",
            stopped=True,
            wrote=False,
            run_code=run_code,
        )

    existing = conn.execute(
        "SELECT * FROM curve_gap_drafts WHERE run_code = ? AND beat_no = ?",
        (run_code, stake["beat_no"]),
    ).fetchone()
    if existing is not None:
        return _result(
            ROUTE_YI,
            "draft_exists",
            f"第{stake['beat_no']}拍已有影子匣草案{existing['draft_code']}，不重复立草案",
            wrote=False,
            run_code=run_code,
            beat_no=stake["beat_no"],
            draft=_draft_dict(existing),
        )

    point = _official_point_at(conn, run_code, stake["sampled_at"])
    if point is not None or stake["state"] == "promoted":
        return _result(
            ROUTE_YI,
            "already_resolved",
            f"第{stake['beat_no']}拍已经升正，影子匣不再立草案",
            wrote=False,
            run_code=run_code,
            beat_no=stake["beat_no"],
            official_point=dict(point) if point is not None else None,
        )

    fault = _validate_reading(density, humidity)
    if fault is not None and not (density is None and humidity is None):
        # 只给了一个值或越界：拒绝；两个都空才允许立「待补测」空草案
        return _result(ROUTE_YI, "bad_reading", fault, stopped=True, wrote=False, run_code=run_code)

    draft_code = f"GD-{run_code.replace('-', '')}-B{stake['beat_no']:02d}-{secrets.token_hex(2)}"
    has_measure = density is not None and humidity is not None
    conn.execute(
        """
        INSERT INTO curve_gap_drafts (
          draft_code, run_code, beat_no, sampled_at, density, humidity,
          source, probe_id, status, created_at, measured_at, official_point_id, request_id
        ) VALUES (?, ?, ?, ?, ?, ?, '补测', ?, 'draft', ?, ?, NULL, ?)
        """,
        (
            draft_code,
            run_code,
            stake["beat_no"],
            stake["sampled_at"],
            density,
            humidity,
            PROBE_MAIN,
            now_text(),
            measured_at or (now_text() if has_measure else None),
            request_id,
        ),
    )
    row = conn.execute(
        "SELECT * FROM curve_gap_drafts WHERE draft_code = ?", (draft_code,)
    ).fetchone()
    return _result(
        ROUTE_YI,
        "draft_created",
        f"第{stake['beat_no']}拍补点草案{draft_code}已放入影子匣；升正前正式曲线仍空着",
        wrote=False,
        shadow_written=True,
        run_code=run_code,
        beat_no=stake["beat_no"],
        draft=_draft_dict(row),
    )


def record_remeasure(
    conn,
    draft_code: str,
    density: float,
    humidity: float,
    measured_at: str | None = None,
    *,
    operator: str = "",
) -> dict:
    row = conn.execute(
        "SELECT * FROM curve_gap_drafts WHERE draft_code = ?", (draft_code,)
    ).fetchone()
    if row is None:
        raise Missing(f"影子匣草案不存在：{draft_code}")
    if row["status"] != "draft":
        return _result(
            ROUTE_YI,
            "draft_locked",
            f"草案{draft_code}状态为{row['status']}，补测值不能再改",
            wrote=False,
            draft=_draft_dict(row),
        )
    fault = _validate_reading(density, humidity)
    if fault:
        return _result(ROUTE_YI, "bad_reading", fault, stopped=True, wrote=False, draft=_draft_dict(row))
    conn.execute(
        """
        UPDATE curve_gap_drafts
        SET density = ?, humidity = ?, measured_at = ?
        WHERE draft_code = ? AND status = 'draft'
        """,
        (float(density), float(humidity), measured_at or now_text(), draft_code),
    )
    row = conn.execute(
        "SELECT * FROM curve_gap_drafts WHERE draft_code = ?", (draft_code,)
    ).fetchone()
    return _result(
        ROUTE_YI,
        "measured",
        f"草案{draft_code}补测到手：烟密度{density} / 湿度{humidity}，可原子升正",
        wrote=False,
        shadow_written=True,
        draft=_draft_dict(row),
    )


def promote_yi_draft(
    conn,
    draft_code: str | None = None,
    run_code: str | None = None,
    beat_no: int | None = None,
    *,
    request_id: str | None = None,
    operator: str = "",
) -> dict:
    if draft_code:
        draft = conn.execute(
            "SELECT * FROM curve_gap_drafts WHERE draft_code = ?", (draft_code,)
        ).fetchone()
        if draft is None:
            raise Missing(f"影子匣草案不存在：{draft_code}")
    else:
        if not run_code:
            return _result(ROUTE_YI, "no_draft", "升正需要 draft_code 或 run_code", stopped=True, wrote=False)
        require_run(conn, run_code)
        stake = _find_stake(conn, run_code, beat_no)
        if stake is None:
            return _result(ROUTE_YI, "stake_missing", "没有断点空桩，无草案可升正", stopped=True, wrote=False, run_code=run_code)
        draft = conn.execute(
            "SELECT * FROM curve_gap_drafts WHERE run_code = ? AND beat_no = ? ORDER BY id DESC LIMIT 1",
            (run_code, stake["beat_no"]),
        ).fetchone()
        if draft is None:
            return _result(
                ROUTE_YI,
                "no_draft",
                f"房次{run_code}第{stake['beat_no']}拍影子匣里没有草案，先立草案",
                stopped=True,
                wrote=False,
                run_code=run_code,
                beat_no=stake["beat_no"],
            )

    if draft["status"] == "promoted":
        point = _official_point_at(conn, draft["run_code"], draft["sampled_at"])
        return _result(
            ROUTE_YI,
            "already_promoted",
            f"草案{draft['draft_code']}已经升正，曲线册该拍只有一个正式点，不重复写",
            wrote=False,
            draft=_draft_dict(draft),
            point=dict(point) if point is not None else None,
        )
    if draft["density"] is None or draft["humidity"] is None:
        return _result(
            ROUTE_YI,
            "awaiting_remeasure",
            f"草案{draft['draft_code']}还没有补测值，补测到手前不得升正，空档继续空着",
            stopped=True,
            wrote=False,
            draft=_draft_dict(draft),
        )

    run_code = draft["run_code"]
    beat_no = draft["beat_no"]
    conn.execute("BEGIN IMMEDIATE")
    try:
        locked_draft = conn.execute(
            "SELECT * FROM curve_gap_drafts WHERE id = ?", (draft["id"],)
        ).fetchone()
        if locked_draft["status"] == "promoted":
            conn.rollback()
            point = _official_point_at(conn, run_code, locked_draft["sampled_at"])
            return _result(
                ROUTE_YI,
                "already_promoted",
                f"草案{locked_draft['draft_code']}已被另一路升正",
                wrote=False,
                draft=_draft_dict(locked_draft),
                point=dict(point) if point is not None else None,
            )

        stake = _find_stake(conn, run_code, beat_no)
        if stake is None:
            conn.rollback()
            return _result(ROUTE_YI, "stake_missing", "断点空桩缺失，升正停手", stopped=True, wrote=False)

        existing = _official_point_at(conn, run_code, stake["sampled_at"])
        if existing is not None or stake["state"] == "promoted":
            conn.rollback()
            return _result(
                ROUTE_YI,
                "already_promoted",
                f"第{beat_no}拍曲线册已有正式点，互斥口径下不重复补",
                wrote=False,
                point=dict(existing) if existing is not None else None,
            )

        acquired, token = _claim_free_token(conn, stake, ROUTE_YI_PROMOTE, request_id)
        if not acquired:
            conn.rollback()
            state = token["state"] if token is not None else "unknown"
            decision = "token_busy" if state == "held" else "already_promoted"
            return _result(
                ROUTE_YI,
                decision,
                f"互斥牌在第{beat_no}拍处于{state}，并发另一路正在补，本路退出",
                stopped=True,
                wrote=False,
                token=dict(token) if token is not None else None,
                draft=_draft_dict(locked_draft),
            )

        try:
            cursor = conn.execute(
                """
                INSERT INTO curve_points (run_code, sampled_at, density, humidity, probe_id, official)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (
                    run_code,
                    stake["sampled_at"],
                    float(locked_draft["density"]),
                    float(locked_draft["humidity"]),
                    PROBE_MAIN,
                ),
            )
            point_id = cursor.lastrowid
        except sqlite3.IntegrityError as exc:
            # 部分唯一索引兜底：并发下另一个事务已写入同一拍正式点
            conn.rollback()
            raise GapConflict(f"第{beat_no}拍已有正式补点，唯一约束拦下双写：{exc}") from exc

        conn.execute(
            """
            UPDATE curve_gap_drafts
            SET status = 'promoted', promoted_at = ?, official_point_id = ?
            WHERE id = ?
            """,
            (now_text(), point_id, locked_draft["id"]),
        )
        conn.execute(
            "UPDATE curve_gap_stakes SET state = 'promoted', route = ?, resolved_at = ? WHERE id = ?",
            (ROUTE_YI, now_text(), stake["id"]),
        )
        conn.execute(
            """
            UPDATE gap_fill_tokens
            SET state = 'done', holder_route = ?, outcome = 'promoted', released_at = ?
            WHERE run_code = ? AND beat_no = ?
            """,
            (ROUTE_YI_PROMOTE, now_text(), run_code, beat_no),
        )
        conn.commit()

        point_row = conn.execute("SELECT * FROM curve_points WHERE id = ?", (point_id,)).fetchone()
        promoted_draft = conn.execute(
            "SELECT * FROM curve_gap_drafts WHERE id = ?", (locked_draft["id"],)
        ).fetchone()
        done_token = _token_for_stake(conn, run_code, beat_no)
        return _result(
            ROUTE_YI,
            "promoted",
            f"草案{promoted_draft['draft_code']}已原子升正：第{beat_no}拍 "
            f"{stake['sampled_at']} 烟密度{point_row['density']} / 湿度{point_row['humidity']} "
            "成为正式曲线点，空档补齐（补测真值，非班末均值）",
            wrote=True,
            run_code=run_code,
            beat_no=beat_no,
            point=dict(point_row),
            draft=_draft_dict(promoted_draft),
            stake=dict(stake) | {"state": "promoted", "route": ROUTE_YI, "resolved_at": now_text()},
            token=dict(done_token) if done_token is not None else None,
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise GapConflict(f"升正并发冲突：{exc}") from exc
