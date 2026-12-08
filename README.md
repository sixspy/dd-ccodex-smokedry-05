# 烟熏干制房

所属领域：其它垂类

子方向：其他

垂类场景：烟熏干制房。当班看的是挂杆占用热力，以及同一房次上的烟密度、湿度两条曲线。登录之后主区有房次曲线台、挂杆热力、风味抽检和烟密度主线曲线台；右侧断点侧栏列出五页入口：房次曲线台、挂杆热力、登录、风味抽检、烟密度主线的房次曲线台。

骨架：挂杆按排位摊成占用热力，房次曲线台同时画烟密度和湿度；门磁、探头、载重、出烟阀、曲线断点、抢挂、试熏可售、冷藏静置、错挂择一、越带择一、出库分预填、错源、抽湿牌、湿干同笔、清灰再开房，这十五处仍是空桩，见 `CUTS.md`。

## 技术栈

- 接口：Python FastAPI
- 页面：Vue 3（CDN）全中文
- 库：SQLite，文件由环境变量 `SMOKE_DB` 指定，缺省 `data/smokehouse.sqlite`
- 容器：根目录单服务 `docker compose up -d --build`，端口 **14111**

## 启动

```text
docker compose up -d --build
```

浏览器打开 `http://127.0.0.1:14115`。

本机直接跑：

```text
pip install -r requirements.txt
uvicorn backend.smokehouse.app:app --host 0.0.0.0 --port 14111
```

测试：

```text
pytest
```

登录工号 `smoke01`，口令 `smoke01`。

冷启动会把 `fixtures/` 灌进空库：三间熏房、四条房次、挂杆行列、曲线节拍、风味条、抽湿牌和一条影子搁置。

## 页面

- 登录
- 房次曲线台（烟密度 / 湿度双曲线，底下是挂杆占用热力条）
- 挂杆热力
- 风味抽检
- 烟密度主线的房次曲线台（只画主探烟密度主线，标出第九拍断点空桩与节拍明细）
- 断点侧栏（登录后右侧常驻）：五页导航 + R-2401 第九拍的断点空桩 / 影子匣草案 / 互斥牌四账，并提供甲（均值填平整笔撤销）、乙（草案入匣→补测→原子升正）操作

## smokedry-05 曲线断点（第 5 刀，已落地）

种子房次 `R-2401` 第九拍（`2026-04-11T07:40:00`，20 分钟节拍）烟密度与湿度双空，种子据此立断点空桩并挂互斥牌。

- 甲路径 `POST /api/smoke/curveshift/gap-fill/jia-mean-attempt`：班末均值（14 个正式点 19.0 / 58.43）强填时，空桩、审计、正式点、牌占用同事务整笔撤销；曲线册不增补点；缺空桩停手，影子匣有在途草案则不混用。旧 `POST .../shift-mean` 仍返回只读待写预览。
- 乙路径 `yi-draft` → `yi-measure` → `yi-promote`：补测真值先入影子匣（对账不计正式曲线），补测到手后在互斥牌保护下原子升正。
- 对账看板 `GET /api/smoke/curveshift/gap-fill/state?run_code=R-2401`。
- 红测→绿测：`pytest tests/sm_f05_gap_jia.py tests/sm_f05_mean_yi.py tests/sm_f05_fill_duo.py`（裸 `pytest` 会连同原 13 项一起跑，共 22 项）。
- 并发双请求脚本：`python3 fill_sm_f05_gap.py [http://127.0.0.1:14111]`（docker 用 `SMOKE_BASE_URL=http://127.0.0.1:14115`）。脚本先立影子匣草案，再两线程同时升正同一拍，回读对账断言曲线册只剩一个正式补点。

## 后端模块

`backend/smokehouse/` 下：`rooms`、`hang_rods`、`curves`、`flavor_qc`、`mutex`、`shadow`、`auth`、`db`（建表与连接）、`seed`。空桩分在 `gates`、`curveshift`（第 5 刀 `gap_fill.py` 已实现断点空桩 / 影子匣 / 互斥牌链）、`contention`、`choices`、`flavorhold`、`lineage`、`weigh`。

读接口前缀 `/api/smoke/`：健康检查、登录、房次、挂杆、曲线、风味样、抽湿牌、影子搁置、断点看板。其余 14 个写入口在 `CUTS.md`，仍返回待写、不改库；第 5 刀的新写入口见上「smokedry-05」。
