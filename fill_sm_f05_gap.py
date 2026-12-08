#!/usr/bin/env python3
"""smokedry-05 · 并发双请求补 R-2401 第九拍（2026-04-11T07:40:00）。

工单要求的争用驱动脚本：

1. 登录（默认 smoke01/smoke01，可用 SMOKE_USER/SMOKE_PASS 覆盖）；
2. 走乙路径：把补测真值先放进影子匣（yi-draft）；
3. 用两个线程、同一时刻对同一草案发两个 yi-promote 请求，
   由断点互斥牌 + 数据库唯一索引仲裁；
4. 回读曲线册与断点看板对账：第九拍必须恰好一个主探正式补点，
   两个请求里至多一路 promoted（另一路 already_promoted/token_busy）。

用法：

    python3 fill_sm_f05_gap.py                         # 默认打 http://127.0.0.1:14111
    SMOKE_BASE_URL=http://127.0.0.1:14115 python3 fill_sm_f05_gap.py   # docker 映射口
    python3 fill_sm_f05_gap.py http://127.0.0.1:14111

只依赖标准库；退出码 0 表示争用口径成立，1 表示曲线册出现两个/零个补点等异常。
"""

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

RUN_CODE = "R-2401"
BEAT_NO = 9
GAP_AT = "2026-04-11T07:40:00"
DEFAULT_DENSITY = 27.0
DEFAULT_HUMIDITY = 52.0

BASE_URL = os.environ.get("SMOKE_BASE_URL", "http://127.0.0.1:14111").rstrip("/")
USERNAME = os.environ.get("SMOKE_USER", "smoke01")
PASSWORD = os.environ.get("SMOKE_PASS", "smoke01")
DENSITY = float(os.environ.get("SMOKE_FILL_DENSITY", str(DEFAULT_DENSITY)))
HUMIDITY = float(os.environ.get("SMOKE_FILL_HUMIDITY", str(DEFAULT_HUMIDITY)))


def call(method: str, path: str, token: str | None = None, body: dict | None = None):
    """发一个 HTTP 请求，返回 (status, payload)。非 2xx 也尽量解析 JSON。"""
    url = f"{BASE_URL}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"detail": raw}
        return exc.code, payload
    except Exception as exc:  # 连接失败等
        return 0, {"detail": f"{type(exc).__name__}: {exc}"}


def login() -> str:
    status, payload = call(
        "POST", "/api/smoke/session/enter",
        body={"username": USERNAME, "password": PASSWORD},
    )
    if status != 200 or not payload.get("token"):
        raise SystemExit(f"登录失败：HTTP {status} {payload}（先启动服务：uvicorn backend.smokehouse.app:app --port 14111）")
    print(f"[登录] {payload.get('display_name')}({payload.get('username')}) @ {BASE_URL}")
    return payload["token"]


def ensure_draft(token: str) -> str:
    status, payload = call(
        "POST", "/api/smoke/curveshift/gap-fill/yi-draft",
        token=token,
        body={
            "run_code": RUN_CODE,
            "beat_no": BEAT_NO,
            "density": DENSITY,
            "humidity": HUMIDITY,
            "request_id": "fill-script-draft",
        },
    )
    if status != 200:
        raise SystemExit(f"影子匣立草案失败：HTTP {status} {payload}")
    draft = payload.get("draft") or {}
    code = draft.get("draft_code")
    print(f"[影子匣] 草案 {code} decision={payload.get('decision')} 值={DENSITY}/{HUMIDITY}")
    if not code:
        raise SystemExit(f"草案回包缺少 draft_code：{payload}")
    return code


def dual_promote(token: str, draft_code: str):
    barrier = threading.Barrier(2)

    def hit(request_id: str):
        barrier.wait(timeout=15)
        status, payload = call(
            "POST", "/api/smoke/curveshift/gap-fill/yi-promote",
            token=token,
            body={"draft_code": draft_code, "request_id": request_id},
        )
        return request_id, status, payload

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(hit, "fill-duo-A"), pool.submit(hit, "fill-duo-B")]
        return [future.result(timeout=60) for future in results]


def reconcile(token: str):
    curves_status, curves = call("GET", f"/api/smoke/kiln-runs/{RUN_CODE}/curves", token=token)
    board_status, board = call(
        "GET", f"/api/smoke/curveshift/gap-fill/state?run_code={RUN_CODE}", token=token
    )
    if curves_status != 200 or board_status != 200:
        raise SystemExit(f"回读对账失败 curves={curves_status} board={board_status}")
    at_gap = [p for p in curves.get("points", []) if p.get("sampled_at") == GAP_AT]
    gap = next((g for g in board.get("gaps", []) if g.get("beat_no") == BEAT_NO), None)
    return curves, board, at_gap, gap


def main(argv: list[str]) -> int:
    global BASE_URL
    if len(argv) > 1 and not argv[1].startswith("-"):
        BASE_URL = argv[1].rstrip("/")

    print(f"=== smokedry-05 并发补拍 {RUN_CODE} 第{BEAT_NO}拍 {GAP_AT} -> {BASE_URL} ===")
    token = login()
    draft_code = ensure_draft(token)

    print("[争用] 两个升正请求同时发出（同一草案、同一空档、同一块互斥牌）")
    outcomes = dual_promote(token, draft_code)
    promoted = 0
    for request_id, status, payload in outcomes:
        decision = payload.get("decision") if isinstance(payload, dict) else None
        detail = payload.get("detail") if isinstance(payload, dict) else payload
        print(f"  - {request_id}: HTTP {status} decision={decision} "
              f"text={payload.get('text', '') if isinstance(payload, dict) else ''} {detail if status not in (200,) else ''}")
        if decision == "promoted":
            promoted += 1

    curves, board, at_gap, gap = reconcile(token)
    official_at_gap = [p for p in at_gap if p.get("official") is True]
    token_state = (gap or {}).get("token") or {}
    if official_at_gap:
        point_text = ", ".join(
            f"{p['sampled_at']} 密度{p['density']}/湿度{p['humidity']} 探{p.get('probe_id')}"
            for p in official_at_gap
        )
    else:
        point_text = "（无）"
    print(f"[对账] 曲线册该拍正式点：{point_text}")
    print(f"[对账] 正式点总数={len(curves.get('points', []))} "
          f"剩余断点={len(curves.get('gaps', []))} "
          f"空桩状态={(gap or {}).get('state')} 路线={(gap or {}).get('route')} "
          f"互斥牌={token_state.get('state')}/{token_state.get('outcome')} "
          f"对账一致={(gap or {}).get('reconciled')}")
    print(f"[对账] 影子匣草案 {board.get('shadow_box', {}).get('draft_count')} 份，"
          f"已升正 {board.get('shadow_box', {}).get('promoted_count')} 份")

    ok = (
        len(official_at_gap) == 1
        and abs(float(official_at_gap[0]["density"]) - DENSITY) < 0.01
        and abs(float(official_at_gap[0]["humidity"]) - HUMIDITY) < 0.01
        and promoted == 1
        and (gap or {}).get("reconciled") is True
    )
    if ok:
        print("结果：通过 —— 互斥牌仲裁成功，曲线册只留下一个正式补点（补测真值，非班末均值）。")
        return 0
    if len(official_at_gap) == 1 and promoted == 0:
        print("结果：该拍此前已升正（幂等重跑），曲线册仍只有一个正式补点。")
        return 0
    print("结果：失败 —— 争用口径被破坏（可能出现两个正式补点或零补点），见上方输出。")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
