"""smokedry-05 · 失败测乙：对着「影子匣」。

工单口径：

- 乙路径把补点草案先放进影子匣（curve_gap_drafts）；
- 补测到手后再原子升正（同一事务写曲线册正式点 + 草案转 promoted +
  断点空桩转 promoted + 互斥牌落 done）；
- 升正前空档仍空着：对账 / 曲线册绝不能把影子匣里的补数当成已经在
  正式曲线上的点（这正是本测要抓的假绿）。
"""

RUN_CODE = "R-2401"
BEAT_NO = 9
GAP_AT = "2026-04-11T07:40:00"
MEASURED = {"density": 27.0, "humidity": 52.0}

STATE_PATH = "/api/smoke/curveshift/gap-fill/state"
DRAFT_PATH = "/api/smoke/curveshift/gap-fill/yi-draft"
MEASURE_PATH = "/api/smoke/curveshift/gap-fill/yi-measure"
PROMOTE_PATH = "/api/smoke/curveshift/gap-fill/yi-promote"
CURVES_PATH = f"/api/smoke/kiln-runs/{RUN_CODE}/curves"


def connect_db():
    from backend.smokehouse.db import connect

    return connect()


def official_gap_row(conn):
    return conn.execute(
        """
        SELECT * FROM curve_points
        WHERE run_code = ? AND sampled_at = ? AND official = 1 AND probe_id = '主探'
        """,
        (RUN_CODE, GAP_AT),
    ).fetchone()


def make_draft(client, headers, **extra):
    payload = {"run_code": RUN_CODE, "beat_no": BEAT_NO}
    payload.update(extra)
    response = client.post(DRAFT_PATH, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["draft"]


def test_shadow_draft_is_not_counted_as_official_curve(authed):
    """草案入匣后：曲线册仍是 14 点、空档仍空，对账把草案单列在影子匣。"""
    client, headers = authed

    draft = make_draft(client, headers, **MEASURED)
    assert draft["status"] == "draft"
    assert draft["on_official_curve"] is False
    assert draft["sampled_at"] == GAP_AT
    assert draft["density"] == MEASURED["density"]
    assert draft["humidity"] == MEASURED["humidity"]

    conn = connect_db()
    try:
        assert official_gap_row(conn) is None
        draft_row = conn.execute(
            "SELECT * FROM curve_gap_drafts WHERE draft_code = ?", (draft["draft_code"],)
        ).fetchone()
        assert draft_row["status"] == "draft"
        assert draft_row["promoted_at"] is None
    finally:
        conn.close()

    curves = client.get(CURVES_PATH, headers=headers).json()
    assert len(curves["points"]) == 14
    assert [p["sampled_at"] for p in curves["points"]].count(GAP_AT) == 0
    assert len(curves["gaps"]) == 1

    board = client.get(STATE_PATH, params={"run_code": RUN_CODE}, headers=headers).json()
    gap = board["gaps"][0]
    assert gap["official_point"] is None
    assert gap["reconciled"] is False
    shadow_drafts = gap["drafts"]
    assert len(shadow_drafts) == 1
    assert shadow_drafts[0]["draft_code"] == draft["draft_code"]
    assert shadow_drafts[0]["on_official_curve"] is False
    # 对账口径的两个计数必须分开：正式曲线册 14，影子匣草案 1
    assert board["curve_book"]["official_point_count"] == 14
    assert board["shadow_box"]["draft_count"] == 1
    assert board["shadow_box"]["promoted_count"] == 0


def test_promote_requires_actual_remeasurement(authed):
    """空草案（补测未到手）不得升正，空档继续空。"""
    client, headers = authed

    draft = make_draft(client, headers)
    assert draft["density"] is None and draft["humidity"] is None

    promoted = client.post(
        PROMOTE_PATH, json={"draft_code": draft["draft_code"]}, headers=headers
    )
    assert promoted.status_code == 200, promoted.text
    body = promoted.json()
    assert body["decision"] == "awaiting_remeasure"
    assert body["wrote"] is False

    conn = connect_db()
    try:
        assert official_gap_row(conn) is None
        assert conn.execute(
            "SELECT status FROM curve_gap_drafts WHERE draft_code = ?",
            (draft["draft_code"],),
        ).fetchone()["status"] == "draft"
    finally:
        conn.close()

    # 补测到手，登记实测值
    measured = client.post(
        MEASURE_PATH,
        json={
            "draft_code": draft["draft_code"],
            "density": MEASURED["density"],
            "humidity": MEASURED["humidity"],
            "measured_at": "2026-04-11T07:42:00",
        },
        headers=headers,
    )
    assert measured.status_code == 200, measured.text
    assert measured.json()["decision"] == "measured"

    promoted = client.post(
        PROMOTE_PATH, json={"draft_code": draft["draft_code"]}, headers=headers
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["decision"] == "promoted"


def test_atomic_promote_adds_exactly_one_real_official_point(authed):
    """补测升正原子完成：曲线册恰好多一个正式点，断点消失，重复升正不重复写。"""
    client, headers = authed

    draft = make_draft(client, headers, **MEASURED)
    response = client.post(
        PROMOTE_PATH,
        json={"draft_code": draft["draft_code"], "request_id": "yi-promote-1"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "promoted"
    assert body["wrote"] is True
    assert body["point"]["sampled_at"] == GAP_AT
    assert body["point"]["density"] == MEASURED["density"]
    assert body["point"]["humidity"] == MEASURED["humidity"]

    conn = connect_db()
    try:
        row = official_gap_row(conn)
        assert row is not None
        assert row["probe_id"] == "主探"
        assert row["official"] == 1
        assert row["density"] == MEASURED["density"]
        assert row["humidity"] == MEASURED["humidity"]
        official_count = conn.execute(
            "SELECT COUNT(*) FROM curve_points WHERE run_code = ? AND official = 1",
            (RUN_CODE,),
        ).fetchone()[0]
        assert official_count == 15
        draft_row = conn.execute(
            "SELECT * FROM curve_gap_drafts WHERE draft_code = ?",
            (draft["draft_code"],),
        ).fetchone()
        assert draft_row["status"] == "promoted"
        assert draft_row["official_point_id"] == row["id"]
        stake = conn.execute(
            "SELECT * FROM curve_gap_stakes WHERE run_code = ? AND beat_no = 9",
            (RUN_CODE,),
        ).fetchone()
        assert stake["state"] == "promoted"
        assert stake["route"] == "yi_shadow"
        token = conn.execute(
            "SELECT * FROM gap_fill_tokens WHERE run_code = ? AND beat_no = 9",
            (RUN_CODE,),
        ).fetchone()
        assert token["state"] == "done"
        assert token["outcome"] == "promoted"
    finally:
        conn.close()

    curves = client.get(CURVES_PATH, headers=headers).json()
    assert len(curves["points"]) == 15
    assert curves["gaps"] == []
    assert curves["cadence_minutes"] == 20
    at_gap = [p for p in curves["points"] if p["sampled_at"] == GAP_AT]
    assert len(at_gap) == 1
    assert at_gap[0]["density"] == 27.0 and at_gap[0]["humidity"] == 52.0

    board = client.get(STATE_PATH, params={"run_code": RUN_CODE}, headers=headers).json()
    gap = board["gaps"][0]
    assert gap["reconciled"] is True
    assert gap["official_point"] is not None
    assert gap["drafts"][0]["on_official_curve"] is True

    # 幂等：同一草案再升正一次，曲线册仍然只有一个补点
    again = client.post(
        PROMOTE_PATH, json={"draft_code": draft["draft_code"]}, headers=headers
    )
    assert again.status_code == 200, again.text
    assert again.json()["decision"] == "already_promoted"
    conn = connect_db()
    try:
        assert official_gap_row(conn) is not None
        assert conn.execute(
            "SELECT COUNT(*) FROM curve_points WHERE run_code = ? AND sampled_at = ? AND official = 1",
            (RUN_CODE, GAP_AT),
        ).fetchone()[0] == 1
    finally:
        conn.close()
