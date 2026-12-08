# 烟熏干制房 · 15 切口空桩

主链路已经接通：登录、列房次、挂杆热力、烟密度湿度曲线、种子。下表第 1~4、6~15 刀都有一个独立文件，接口能点到，返回待写，不改库；**第 5 刀（smokedry-05 曲线断点）已按工单落地为真实的断点处置链**，见文末说明。

| 序号 | 切口 | 空桩文件 | 接口 |
| --- | --- | --- | --- |
| 1 | 熏房门磁扣未合禁落正式烟密度曲线点 | `backend/smokehouse/gates/door_latch.py` | POST `/api/smoke/gates/door-latch/official-point` |
| 2 | 湿度探头漂移超阈禁启动干制计时 | `backend/smokehouse/gates/probe_drift.py` | POST `/api/smoke/gates/probe-drift/start-dry-clock` |
| 3 | 挂杆载重未复核禁升降挂架 | `backend/smokehouse/gates/rod_load_review.py` | POST `/api/smoke/gates/rod-load/raise-rack` |
| 4 | 出烟阀半开禁写风味抽检合格戳 | `backend/smokehouse/gates/vent_half.py` | POST `/api/smoke/gates/vent/flavor-pass-stamp` |
| 5 | 曲线断点禁用班末均值填平入库 | `backend/smokehouse/curveshift/gap_fill.py` | POST `/api/smoke/curveshift/gap-fill/shift-mean` |
| 6 | 同挂杆号双路抢挂生坯 | `backend/smokehouse/contention/dual_hang.py` | POST `/api/smoke/contention/dual-hang` |
| 7 | 试熏批被库页标成可售成品 | `backend/smokehouse/contention/trial_sale.py` | POST `/api/smoke/contention/trial-sale-mark` |
| 8 | 冷藏静置未满点禁开第二段熏程 | `backend/smokehouse/contention/chill_hold.py` | POST `/api/smoke/contention/second-smoke` |
| 9 | 错挂生坯须整杆回退或影子隔离择一 | `backend/smokehouse/choices/mis_hang.py` | POST `/api/smoke/choices/mis-hang` |
| 10 | 烟密度越带须整房停熏或单杆摘除择一 | `backend/smokehouse/choices/density_band.py` | POST `/api/smoke/choices/density-band` |
| 11 | 风味样未回前禁预填出库风味分 | `backend/smokehouse/flavorhold/prefill_outbound.py` | POST `/api/smoke/flavorhold/prefill-outbound` |
| 12 | 生坯批次跨房错挂致错源检定 | `backend/smokehouse/lineage/cross_room_lot.py` | POST `/api/smoke/lineage/cross-room` |
| 13 | 双请求抢抽湿机位占用牌 | `backend/smokehouse/lineage/dehumidifier_token.py` | POST `/api/smoke/lineage/dehumidifier-token` |
| 14 | 入熏湿重与出熏干重须同笔对齐 | `backend/smokehouse/weigh/wet_dry_align.py` | POST `/api/smoke/weigh/wet-dry-align` |
| 15 | 清灰未完成禁开下一房次 | `backend/smokehouse/weigh/ash_clearance.py` | POST `/api/smoke/weigh/ash-next-run` |

满点与否按该房次曲线末点对照静置截止，不看服务器墙上的时钟。择一的两条分别是：错挂用「整杆回退」或「影子隔离」；越带用「整房停熏」或「单杆摘除」。两条都还不会落库。

## 第 5 刀 smokedry-05：曲线断点禁用班末均值填平入库（已落地）

夹具：种子房次 `R-2401` 第九拍（节拍 20 分钟，规范时刻 `2026-04-11T07:40:00`）烟密度、湿度双空。种子在 `curve_gap_stakes` 立断点空桩（state=open），并在 `gap_fill_tokens` 挂一块 free 互斥牌。

两条路线口径不混用：

- 甲路径（主链路）：旧接口 `POST /api/smoke/curveshift/gap-fill/shift-mean` 保留只读预览契约；新增 `POST /api/smoke/curveshift/gap-fill/jia-mean-attempt`。班末均值（R-2401 为 19.0 / 58.43）若被填进空档并记成正式点，空桩、尝试审计 `gap_fill_attempts`、`curve_points` 均值点、牌占用在同一 `BEGIN IMMEDIATE` 事务内整笔撤销；曲线册不增加补点，空桩仍 open、牌回 free。缺断点空桩返回 `stake_missing` 停手；影子匣有在途草案返回 `shadow_draft_in_flight`。
- 乙路径：`POST /curveshift/gap-fill/yi-draft`（补点草案进 `curve_gap_drafts` 影子匣，不进曲线册）→ `POST /curveshift/gap-fill/yi-measure`（补测真值到手）→ `POST /curveshift/gap-fill/yi-promote`（互斥牌条件认领 + 单事务原子升正：写主探正式点、草案 promoted、空桩 promoted(route=yi_shadow)、牌 done）。升正前 `GET /curveshift/gap-fill/state` 与曲线对账都把草案单列、不计入正式曲线。
- 并发仲裁：`BEGIN IMMEDIATE` 串行化 + 牌 `free→held→done` 条件更新 + `curve_points(run_code, sampled_at)` 对主探正式点的部分唯一索引，保证两路并发时该拍至多一个正式补点。争用脚本 `fill_sm_f05_gap.py` 双请求同升一拍；红测为 `tests/sm_f05_gap_jia.py`、`tests/sm_f05_mean_yi.py`、`tests/sm_f05_fill_duo.py`。
- 前端：登录后右侧「断点侧栏」(`frontend/js/gap_sidebar.js`) 并读四本账、提供甲乙操作，并列出五页：房次曲线台、挂杆热力、登录、风味抽检、烟密度主线的房次曲线台（`frontend/js/density_main.js`）。
