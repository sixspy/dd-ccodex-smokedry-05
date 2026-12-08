"""smokedry-05 · 失败测甲：对着「断点空桩」。

工单口径（编号 smokedry-05，主链路＝曲线断点禁用班末均值填平入库）：

- 先复现夹具：种子房次 R-2401 第九拍（节拍 20 分钟，05:00 起，
  第九拍规范时刻 2026-04-11T07:40:00）烟密度与湿度双空；
- 甲路径把断点原样与整笔事务绑在一起：一旦用班末均值填洞，
  整笔撤销，曲线册不增加任何补点，断点空桩仍开着；
- 主链路须联查影子匣；缺了断点空桩则停，不得硬填。
"""

from concurrent.futures import ThreadPoolExecutor  # noqa: F401  (保持与另两测同风格)

RUN_CODE = "R-2401"
BEAT_NO = 9
GAP_AT = "2026-04-11T07:40:00"
AFTER_AT = "2026-04-11T07:20:00"
BEFORE_AT = "2026-04-11T08:00:00"
CADENCE_MINUTES = 20
# 14 个正式点的班末均值：密度 266/14=19.0；湿度 818/14=58.428...→58.43
SHIFT_MEAN = {"density": 19.0, "humidity": 58.43, "samples": 14}

JIA_PATH = "/api/smoke/curveshift/gap-fill/jia-mean-attempt"
STATE_PATH = "/api/smoke/curveshift/gap-fill/state"
YI_DRAFT_PATH = "/api/smoke/curveshift/gap-fill/yi-draft"
CURVES_PATH = f"/api/smoke/kiln-runs/{RUN_CODE}/curves"


def connect_db():
    from backend.smokehouse.db import connect

    return connect()


def official_at(conn, sampled_at: str):
    return conn.execute(
        """
        SELECT * FROM curve_points
        WHERE run_code = ? AND sampled_at = ? AND official = 1 AND probe_id = '主探'
        """,
        (RUN_CODE, sampled_at),
    ).fetchall()


def stake_row(conn, run_code=RUN_CODE, beat_no=BEAT_NO):
    return conn.execute(
        "SELECT * FROM curve_gap_stakes WHERE run_code = ? AND beat_no = ?",
        (run_code, beat_no),
    ).fetchone()


def token_row(conn, run_code=RUN_CODE, beat_no=BEAT_NO):
    return conn.execute(
        "SELECT * FROM gap_fill_tokens WHERE run_code = ? AND beat_no = ?",
        (run_code, beat_no),
    ).fetchone()


def test_fixture_reproduces_ninth_beat_empty_stake(authed):
    """复现夹具：第九拍双空，曲线册只有 14 个正式点，断点空桩在册。"""
    client, headers = authed

    curves = client.get(CURVES_PATH, headers=headers)
    assert curves.status_code == 200, curves.text
    body = curves.json()
    assert len(body["points"]) == 14
    assert body["cadence_minutes"] == CADENCE_MINUTES
    assert body["gaps"] == [
        {"after": AFTER_AT, "before": BEFORE_AT, "minutes": 40}
    ]
    assert all(point["sampled_at"] != GAP_AT for point in body["points"])

    conn = connect_db()
    try:
        assert official_at(conn, GAP_AT) == []
        stake = stake_row(conn)
        assert stake is not None, "种子必须为第九拍立断点空桩"
        assert stake["sampled_at"] == GAP_AT
        assert stake["cadence_minutes"] == CADENCE_MINUTES
        assert stake["state"] == "open"
        assert stake["density_value"] is None and stake["humidity_value"] is None
        token = token_row(conn)
        assert token is not None, "断点上必须挂互斥牌"
        assert token["state"] == "free"
    finally:
        conn.close()

    board = client.get(STATE_PATH, params={"run_code": RUN_CODE}, headers=headers)
    assert board.status_code == 200, board.text
    gaps = board.json()["gaps"]
    assert len(gaps) == 1
    gap = gaps[0]
    assert gap["beat_no"] == BEAT_NO
    assert gap["sampled_at"] == GAP_AT
    assert gap["stake"]["state"] == "open"
    assert gap["official_point"] is None
    assert gap["token"]["state"] == "free"


def test_jia_shift_mean_fill_is_rolled_back_as_one_transaction(authed):
    """失败测甲本体：班末均值补洞必须整笔撤销，曲线册不留正式补点。"""
    client, headers = authed

    curves = client.get(CURVES_PATH, headers=headers).json()
    assert curves["shift_mean"] == SHIFT_MEAN

    response = client.post(
        JIA_PATH,
        json={"run_code": RUN_CODE, "beat_no": BEAT_NO, "request_id": "jia-red-01"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["route"] == "jia"
    assert body["decision"] in ("mean_fill_rolled_back", "mean_fill_forbidden")
    assert body["rolled_back"] is True
    assert body["wrote"] is False
    assert body["attempted"]["sampled_at"] == GAP_AT
    assert body["attempted"]["density"] == SHIFT_MEAN["density"]
    assert body["attempted"]["humidity"] == SHIFT_MEAN["humidity"]

    conn = connect_db()
    try:
        # 曲线册：空档时刻没有任何正式点，正式点总数仍是种子的 14 个
        assert official_at(conn, GAP_AT) == []
        official_count = conn.execute(
            "SELECT COUNT(*) FROM curve_points WHERE run_code = ? AND official = 1",
            (RUN_CODE,),
        ).fetchone()[0]
        assert official_count == 14
        # 断点空桩原样开着，互斥牌回到空闲
        assert stake_row(conn)["state"] == "open"
        assert token_row(conn)["state"] == "free"
        # 整笔撤销：连这次尝试的审计桩都不能留下
        attempts = conn.execute(
            "SELECT COUNT(*) FROM gap_fill_attempts WHERE run_code = ? AND beat_no = ?",
            (RUN_CODE, BEAT_NO),
        ).fetchone()[0]
        assert attempts == 0
    finally:
        conn.close()

    again = client.get(CURVES_PATH, headers=headers).json()
    assert len(again["points"]) == 14
    assert len(again["gaps"]) == 1
    assert again["gaps"][0]["minutes"] == 40


def test_jia_stops_when_breakpoint_stake_missing(authed):
    """缺了断点空桩则停：R-2400 曲线连续、没有空桩，甲路径不得自行造桩硬填。"""
    client, headers = authed

    response = client.post(JIA_PATH, json={"run_code": "R-2400"}, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "stake_missing"
    assert body["stopped"] is True
    assert body["wrote"] is False

    conn = connect_db()
    try:
        # R-2400 种子 9 个点，一个不多
        count = conn.execute(
            "SELECT COUNT(*) FROM curve_points WHERE run_code = 'R-2400'"
        ).fetchone()[0]
        assert count == 9
        assert stake_row(conn, "R-2400", 9) is None
    finally:
        conn.close()


def test_jia_jointly_checks_shadow_box_and_never_mixes_routes(authed):
    """主链路须联查影子匣：乙的草案在匣时，甲不得再走均值补洞，两路不混用。"""
    client, headers = authed

    draft_resp = client.post(
        YI_DRAFT_PATH,
        json={
            "run_code": RUN_CODE,
            "beat_no": BEAT_NO,
            "density": 27.0,
            "humidity": 52.0,
            "request_id": "yi-before-jia",
        },
        headers=headers,
    )
    assert draft_resp.status_code == 200, draft_resp.text
    draft_code = draft_resp.json()["draft"]["draft_code"]

    jia = client.post(
        JIA_PATH,
        json={"run_code": RUN_CODE, "beat_no": BEAT_NO, "request_id": "jia-after-yi"},
        headers=headers,
    )
    assert jia.status_code == 200, jia.text
    body = jia.json()
    assert body["decision"] == "shadow_draft_in_flight"
    assert body["wrote"] is False

    conn = connect_db()
    try:
        assert official_at(conn, GAP_AT) == []
        draft = conn.execute(
            "SELECT * FROM curve_gap_drafts WHERE draft_code = ?", (draft_code,)
        ).fetchone()
        assert draft["status"] == "draft"
        assert stake_row(conn)["state"] == "open"
        assert token_row(conn)["state"] == "free"
    finally:
        conn.close()
