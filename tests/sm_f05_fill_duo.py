"""smokedry-05 · 争用失败测：对着「互斥牌」。

工单口径：并发双请求同时补 R-2401 第九拍同一处空档时，
没有互斥牌（或只做了单点假绿）的实现会让曲线册留下两个正式补点。
正确口径：断点上的互斥牌串行化临界区，两路最多一路升正成功，
曲线册在该时刻至多一个正式点；落败方拿到 token_busy / already_promoted。
"""

import threading
from concurrent.futures import ThreadPoolExecutor

RUN_CODE = "R-2401"
BEAT_NO = 9
GAP_AT = "2026-04-11T07:40:00"
MEASURED = {"density": 27.0, "humidity": 52.0}

DRAFT_PATH = "/api/smoke/curveshift/gap-fill/yi-draft"
PROMOTE_PATH = "/api/smoke/curveshift/gap-fill/yi-promote"
JIA_PATH = "/api/smoke/curveshift/gap-fill/jia-mean-attempt"


def connect_db():
    from backend.smokehouse.db import connect

    return connect()


def gap_official_count(conn):
    return conn.execute(
        """
        SELECT COUNT(*) FROM curve_points
        WHERE run_code = ? AND sampled_at = ? AND official = 1 AND probe_id = '主探'
        """,
        (RUN_CODE, GAP_AT),
    ).fetchone()[0]


def test_two_concurrent_promotes_leave_single_official_point(authed):
    """两个升正请求同时打同一草案：互斥牌仲裁，只允许一个正式补点。"""
    client, headers = authed

    draft = client.post(
        DRAFT_PATH,
        json={"run_code": RUN_CODE, "beat_no": BEAT_NO, **MEASURED},
        headers=headers,
    )
    assert draft.status_code == 200, draft.text
    draft_code = draft.json()["draft"]["draft_code"]

    barrier = threading.Barrier(2)

    def hit(request_id):
        barrier.wait(timeout=10)
        return client.post(
            PROMOTE_PATH,
            json={"draft_code": draft_code, "request_id": request_id},
            headers=headers,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(hit, "duo-A"), pool.submit(hit, "duo-B")]
        responses = [future.result(timeout=60) for future in futures]

    for response in responses:
        assert response.status_code == 200, response.text
    decisions = sorted(response.json()["decision"] for response in responses)
    promoted = [d for d in decisions if d == "promoted"]
    assert len(promoted) == 1, f"应当恰好一路升正成功，实际 decisions={decisions}"
    assert set(decisions) <= {"promoted", "already_promoted", "token_busy"}

    conn = connect_db()
    try:
        assert gap_official_count(conn) == 1
        row = conn.execute(
            """
            SELECT density, humidity, probe_id, official FROM curve_points
            WHERE run_code = ? AND sampled_at = ? AND official = 1 AND probe_id = '主探'
            """,
            (RUN_CODE, GAP_AT),
        ).fetchone()
        assert row["density"] == MEASURED["density"]
        assert row["humidity"] == MEASURED["humidity"]

        total_official = conn.execute(
            "SELECT COUNT(*) FROM curve_points WHERE run_code = ? AND official = 1",
            (RUN_CODE,),
        ).fetchone()[0]
        assert total_official == 15

        token_count = conn.execute(
            "SELECT COUNT(*) FROM gap_fill_tokens WHERE run_code = ? AND beat_no = ?",
            (RUN_CODE, BEAT_NO),
        ).fetchone()[0]
        assert token_count == 1, "同一空档只应有一块互斥牌"
        token = conn.execute(
            "SELECT state, outcome, holder_route FROM gap_fill_tokens WHERE run_code = ? AND beat_no = ?",
            (RUN_CODE, BEAT_NO),
        ).fetchone()
        assert token["state"] == "done"
        assert token["outcome"] == "promoted"
        assert token["holder_route"] == "yi_promote"

        draft_row = conn.execute(
            "SELECT status FROM curve_gap_drafts WHERE draft_code = ?", (draft_code,)
        ).fetchone()
        assert draft_row["status"] == "promoted"

        stake = conn.execute(
            "SELECT state, route FROM curve_gap_stakes WHERE run_code = ? AND beat_no = ?",
            (RUN_CODE, BEAT_NO),
        ).fetchone()
        assert stake["state"] == "promoted"
        assert stake["route"] == "yi_shadow"
    finally:
        conn.close()


def test_jia_mean_and_yi_promote_racing_same_gap_never_two_points(authed):
    """甲（均值填洞）与乙（影子匣升正）两路并发抢同一空档：不得各落一个正式点。"""
    client, headers = authed

    draft = client.post(
        DRAFT_PATH,
        json={"run_code": RUN_CODE, "beat_no": BEAT_NO, **MEASURED},
        headers=headers,
    )
    assert draft.status_code == 200, draft.text
    draft_code = draft.json()["draft"]["draft_code"]

    barrier = threading.Barrier(2)

    def hit_jia():
        barrier.wait(timeout=10)
        return client.post(
            JIA_PATH,
            json={"run_code": RUN_CODE, "beat_no": BEAT_NO, "request_id": "race-jia"},
            headers=headers,
        )

    def hit_yi():
        barrier.wait(timeout=10)
        return client.post(
            PROMOTE_PATH,
            json={"draft_code": draft_code, "request_id": "race-yi"},
            headers=headers,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        jia_future = pool.submit(hit_jia)
        yi_future = pool.submit(hit_yi)
        jia_resp = jia_future.result(timeout=60)
        yi_resp = yi_future.result(timeout=60)

    assert jia_resp.status_code == 200, jia_resp.text
    assert yi_resp.status_code == 200, yi_resp.text
    jia_decision = jia_resp.json()["decision"]
    yi_decision = yi_resp.json()["decision"]
    assert jia_decision in {
        "mean_fill_rolled_back",
        "mean_fill_forbidden",
        "shadow_draft_in_flight",
        "already_resolved",
        "token_busy",
    }
    assert yi_decision in {"promoted", "already_promoted", "token_busy"}
    if yi_decision == "promoted":
        assert jia_decision != "promoted"

    conn = connect_db()
    try:
        # 无论谁抢到牌，曲线册在第九拍至多一个正式点，且只能是补测真值
        assert gap_official_count(conn) == 1
        row = conn.execute(
            """
            SELECT density, humidity FROM curve_points
            WHERE run_code = ? AND sampled_at = ? AND official = 1
            """,
            (RUN_CODE, GAP_AT),
        ).fetchone()
        assert row["density"] == MEASURED["density"]
        assert row["humidity"] == MEASURED["humidity"]
        # 班末均值 19.0/58.43 永远不能以正式点落进 07:40
        mean_like = conn.execute(
            """
            SELECT COUNT(*) FROM curve_points
            WHERE run_code = ? AND sampled_at = ? AND official = 1
              AND ABS(density - 19.0) < 0.01 AND ABS(humidity - 58.43) < 0.01
            """,
            (RUN_CODE, GAP_AT),
        ).fetchone()[0]
        assert mean_like == 0
    finally:
        conn.close()
