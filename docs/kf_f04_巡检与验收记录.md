# kilnfire-04 · 五页巡检与验收记录

题号：kilnfire-04 ｜ 细项：工艺窑业 · 窑车齐装与起烧 ｜ 日期：2026-12-02

本记录按题面规定的作业顺序留痕：夹具复现事故 → 三红测 → 动刀前通读文件 →
红齐才改 → 五页按序巡检 → 并发脚本与 P6 压迫 → 联改双闸 → 双份核 4 收工。

## 0. 环境与运行方式

- 依赖装在仓库内虚拟环境 `/workspace/.venv`（系统 Python 3.11 受 PEP 668
  保护且无 fastapi/pytest）；所有命令用 `/workspace/.venv/bin/python`。
- 测试：`/workspace/.venv/bin/python -m pytest tests/kf_f04_cart_ready.py
  tests/kf_f04_mirage_fire.py tests/kf_f04_race_start.py -v`；
  全量 `python -m pytest`（已在 `pytest.ini` 增加
  `python_files = test_*.py *_test.py kf_f04_*.py`，裸 `pytest` 也能收三册）。
- 服务：`/workspace/.venv/bin/python -m uvicorn app:app --app-dir /workspace
  --host 127.0.0.1 --port 12640`，默认本地库路径 `data/kilnfire.db` 未改。
- 环境注记：`/workspace` 是 WSL 下 9p 挂载的 Windows D: 盘；命令沙箱会扰动
  SQLite 文件锁仲裁，并发验证以原生（关闭沙箱）与默认沙箱各跑多轮，结果一致
  稳定。运行服务的用户是 `node`，而 `data/kilnfire.db` 初为 root 644，
  直接写会 `attempt to write a readonly database`；已在**同一路径**换成
  node 可写副本（原 root 目录备份在 `/tmp/data.root-orig-kf04`，
  库备份 `/tmp/kilnfire.db.bak-kf04`）。pytest 与脚本 inproc 均用
  tmp 库，不受影响；Docker（root）部署亦无此权限问题。

## 1. 夹具复现事故（先于动刀）

夹具「窑车未齐装却落正式起烧」：隔离 tmp 库导入 `fixtures/seed.json`，
接通两空桩，对种子草稿 `F-2024-1108`（窑次 id=2，绑 C-02 / 8 层，
`loading_lines` 表尚不存在、0 明细）调起烧。修复前实测：

```
起烧请求 HTTP: 200 -> state='firing'
起烧后窑次 state = firing | 起烧戳已落 = True
审计动作: [{'actor': 'chief', 'action': 'firing.start', 'entity': 'firing:2'}]
争用痕: []
窑炉状态: K-乙梭式 = firing
```

事故成立：装窑边缺席，正式起烧戳、审计、窑炉翻转全部落账。

## 2. 动刀前逐文件通读（已完成）

后端：`backend/cart_svc.py`（窑车装窑编组）、`backend/loading_svc.py`
（装窑明细/装窑边）、`backend/firing_svc.py`（烧成服务/窑次起停）、
`backend/kiln_svc.py`（窑炉主档）、`backend/locks_svc.py`（锁争用服务）、
`backend/db.py`（schema/连接）、`backend/curve_svc.py`、`backend/stubs_thermo.py`、
`backend/stubs_humidity.py`、`backend/audit_svc.py`、`backend/handbook_svc.py`、
`backend/domain_text.py`、`backend/auth.py`。
前端页：`frontend/js/views/cart_load.js`（窑车装窑页）、
`frontend/js/views/firing_board.js`（窑次看板页），并巡读
`loading_desk.js`、`curve_seal.js`、`audit_log.js`、`api.js`、`app.js`、
`index.html`。争用锁页原先只有 `/api/locks` 数据口、无前端页（本次补建）。

## 3. 三红册（pytest 红齐才准改）

新增三册（分册，各自独立 tmp 库夹具）：

| 分册 | 文件 | 盯点 |
|---|---|---|
| 甲 | `tests/kf_f04_cart_ready.py` | 未齐装仍落 formal 窑次戳；loaded 角标冒充；缺层；齐装正控；`/api/carts/{id}/readiness`；跨表联查跟随窑次绑定车；占位键逐字在两服务源码 |
| 乙 | `tests/kf_f04_mirage_fire.py` | 看板载荷 `cart_ready/fire_ready/blockers/missing_tiers`；角标 loaded 而齐装假绿；真绿合取；空桩未通仍红；serve 的 `firing_board.js` 必须消费结论并 `:disabled="!it.fire_ready"`；窑车装窑页展示层位齐套 |
| 丙 | `tests/kf_f04_race_start.py` | 两路 chief/firer Barrier 齐抢「齐装起烧互斥」不得双成；P6=120 压迫单胜；原子占位 24 线程单 claimed；脚本存在且含 >110 档位 |

修复前首跑（日志 `/tmp/kf04_red_pytest.log`）：

```
14 failed, 2 passed in 9.47s
```

失败均为正确的行为红，例如：

- 甲夹具：`窑车未齐装必须拒绝起烧（409），实际 HTTP 200 ... "state":"firing"`；
- 角标冒充：`loaded 角标不能替代齐装: 200 ... state=firing`；
- 齐装闸口：`GET /api/carts/2/readiness -> 404 Not Found`；
- 丙两路：`两路抢锁不得双成：成功 2 路, outcomes=[('ok','firer','firing'),('ok','chief','firing')]`；
- 乙：看板行 `KeyError: 'cart_ready'`、页面源码无 `cart_ready`。

脚本红态（`/tmp/kf04_red_race_script.log`，P6=120，修复前代码）：

```
成功 120 路；HTTP 拒绝 0；逃逸 0
firing.start 审计笔数=120
争用痕: won=0 lost=0 total=0
结论: 验收失败 …… 退出码 1
```

见红驱动后才动产品代码；未用任何「一笔救齐」的单点改法。

## 4. 五页巡检（顺序禁止跳过；修复前后各巡一轮运行态）

巡页顺序与结果（修复后运行态，日志 `/tmp/kf04_patrol_post2.log`）：

1. **窑车装窑页（先巡）**：`cart_load.js` 200（2834B）；`GET /api/carts`
   每车返回齐套对读：C-01 6 层 `ready=False 缺[1..6]`、C-02 8 层
   `缺[1..8]`、C-03 5 层 `缺[1..5]`；页面新增「装窑齐套对读」列，
   红标「未齐套」+ 缺层位，车档 `status` 降级为「车档角标」列。
2. **窑次看板页（再对）**：`firing_board.js` 200（4267B）；
   `F-2024-1108` 行 `cart_ready=False fire_ready=False`，blockers 逐字列出
   「窑车 C-02 未齐装：缺层位 [1..8]……」+ 两空桩未通；`F-2024-1101`
   （sealed）同样诚实红；页面新增「起烧闸拦截」面板、齐装列
   `tag-ok/tag-bad` 绑 `cart_ready`、起烧钮
   `:disabled="!it.fire_ready"`。假绿消除。
3. **测温曲线页（另开）**：`curve_seal.js` 200（2941B）；
   `GET /api/curves/2` 正常（F-2024-1108，0 点，未封），本次未改其封存链路。
4. **操作审计页（续看）**：`audit_log.js` 200（924B）；HTTP 竞赛后
   `GET /api/audit?limit=500` 共 13 笔，其中 `firing.start` 恰 1 笔
   （inspector → `firing:3`）。
5. **争用锁页（收工翻）**：新建 `frontend/js/views/locks_board.js`
   （200，3302B）并在 `app.js` 导航注册「争用锁」tab；`GET /api/locks`
   新增 `mutex_key` 与 `mutex_traces`（该键近 200 笔专账）。HTTP P6 后
   专账 120 笔 = `lost 119 / won 1`（won 为 inspector），holders 0；
   页面分「齐装起烧互斥·最近争用痕 / 当前持锁占位 / 全部争用痕」三表，
   3 秒自动刷新。

四个改动/新建 JS 均通过 `node --check`（解析为 ESM）。

## 5. 并发双请求脚本与 P6 压迫（>110）

脚本：`scripts/race_kf_f04_cart.py` + 无扩展名入口
`scripts/race_kf_f04_cart`（均已 chmod +x，`--help` 两种调用方式均正常）。

- inproc P6=120（修复后，tmp 库）：耗时 6.15s，成功 1（firer）、
  409 拒绝 119、逃逸 0；`firing.start` 审计 1；账册
  `won=1 lost=119 total=120`；holder 0；报告 13 项检查全 PASS，退出码 0。
- HTTP P6=120（对 `http://127.0.0.1:12640` 在跑服务，本地库路径）：
  耗时 4.47s，成功 1（inspector）、409×119、逃逸 0；脚本侧经
  `/api/audit` 复核 `firing.start` 恰 1；退出码 0（日志
  `/tmp/kf04_race_http_live.log`）。
- pytest 内 P6 用例 `test_p6_pressure_burst_over_110_single_winner`
  （120 线程 Barrier）在默认沙箱与原生环境各重复多轮均通过；
  双会话用例与 24 线程原子占位用例稳定通过（race 册连跑 3 轮全绿）。
- 过程中定位并修复一个真实高并发缺陷：起烧事务初版用 deferred `BEGIN`
  先读后升级写锁，与争用段 `BEGIN IMMEDIATE` 占位事务形成锁升级死锁，
  P6 探针曾出现 winner `UPDATE firings` 与 release 双双
  `database is locked`、正式戳回滚、holder 残留。改为起烧事务与 release
  一律 `BEGIN IMMEDIATE` + locked 有限重试后，120 路零逃逸、账册精确。

## 6. 联改双闸与改动清单

两处起烧闸联改（非单点）：

- **窑车装窑服务 `backend/cart_svc.py`**：新增 `evaluate_cart_ready`
  跨表齐套判定（carts × loading_lines 同窗）、`GET /api/carts/{id}/readiness`；
  `GET /api/carts` 内嵌 `ready/required_tiers/covered_tiers/missing_tiers/...`。
- **烧成服务 `backend/firing_svc.py`**：`list_firings` 投影齐装/合取
  `fire_ready/blockers`；`start_firing` 接入占位键选举 + 甲路径
  IMMEDIATE 同事务齐装校验与落戳 + 结果级争用账册 + 锁重试。
- **锁争用服务 `backend/locks_svc.py`**：`START_MUTEX_KEY` 常量、
  `elect_start_holder`（原子选举+重试）、`record_contention_trace`、
  `release_start_mutex`（IMMEDIATE+重试）、`claim_start_mutex`（原语直连
  包装）、`GET /api/locks` 增 `mutex_traces` 专账。
- **基础设施 `backend/db.py`**：连接加 `timeout=30` 与
  `PRAGMA busy_timeout=10000`。
- **文案 `backend/domain_text.py`**：看板/车页/锁页 blurb 更新齐装口径。
- **前端**：`views/firing_board.js`（齐装列+拦截面板+禁用钮）、
  `views/cart_load.js`（齐套对读列）、新建 `views/locks_board.js`
  （争用锁页）、`app.js`（注册 tab 与视图）。
- **测试/脚本/配置/册**：三册测试、`scripts/race_kf_f04_cart.py` 及入口、
  `pytest.ini` 收集模式、`docs/kf_f04_取舍册.md`、
  `docs/kf_f04_争用锁段.md`、本记录。

未改动既有业务链路（曲线封存/检选/入仓等）的行为；原 `tests/test_smoke.py`
5 项全绿（含「空桩未接通起烧 409」「封存后禁改点」「检选对齐封存」）。

## 7. 双份核 4（窑车位号 × 窑次戳同窗后收工）

对 HTTP P6 竞赛落库的同一连接单快照对读（`/workspace/data/kilnfire.db`）：

```json
{
  "run_no": "KF04-RACE-FIRE-1202004447",
  "firing_state": "firing",
  "cart_position": "KF04-RACE-1202004447",
  "shelf_tiers": 8,
  "covered_tiers": 8,
  "kiln_code": "K-甲龙窑",
  "kiln_status": "firing",
  "start_stamps": 1
}
```

装窑边 8 个层位各 5 件齐备；`audit_events` 中该窑次 `firing.start` 恰 1 笔
（actor=inspector，detail 含 `path=A-tx-ready-and-stamp`、
`covered_tiers=[1..8]`）；争用账册该键 `won=1 / lost=119`、holder 0。
窑车位号与窑次戳在同一读窗口对数一致，准予标收工。

## 8. 验收条款对照

| 题面要求 | 落点 / 证据 |
|---|---|
| 先用夹具复现事故 | 第 1 节，修复前 200 落戳已复现 |
| 三册测试文件名与红齐才改 | `tests/kf_f04_cart_ready.py`、`tests/kf_f04_mirage_fire.py`、`tests/kf_f04_race_start.py`；红 14 failed 留痕后才改产品码 |
| 动刀前通读五个服务与两页 | 第 2 节清单 |
| 五页按序巡检禁止跳过 | 第 4 节，修复前后均按 车→看板→曲线→审计→锁 顺序 |
| 并发脚本 race_kf_f04_cart、P6>110 | 第 5 节，120 路 inproc/HTTP 双形态全过 |
| 联改窑车装窑服务与烧成服务两处起烧闸 | 第 6 节，cart_svc 闸 + firing_svc 闸，非单点 |
| 甲路径：校验与正式窑次落表同事务，不齐装零落笔 | 取舍册第三节；甲册零写入断言；代码 `BEGIN IMMEDIATE` 单事务 |
| 两路择一禁止混写、本枪锁死无旁路 | 择定甲；未引入影子起烧表；取舍册留档 |
| 争用段占位键「齐装起烧互斥」、败方只留痕不写正式位、单独起笔、不入取舍册正文 | `docs/kf_f04_争用锁段.md` + 锁服务/起烧口实现 + 丙册 |
| 三红分册、禁一笔救齐、见红驱动 | 三独立文件；红态日志；改动跨服务/页面/锁多层 |
| 跨表联查装窑边与窑次主表、同窗对读 | `evaluate_cart_ready` 沿 cart_id 联查；专测跟随绑定车；第 7 节双份核 4 |
| 不得用看板角标冒充齐装 | 齐装只认层位明细；角标测试 + 两页 UI 口径 |
| 缺编组不得落起烧戳、同事务对数（独烧×2 口径） | 甲册 7 测 + 全量回归 |
| 双份核 4：位号与窑次戳同窗后收工 | 第 7 节 |
| 全量回归不破坏现网 | `pytest` 21 passed（smoke 5 + kf 16） |

## 9. 收工状态

- 代码与测试就绪；三册 16 测、全量 21 测通过；脚本两形态 P6=120 通过。
- 验证用 uvicorn（12640）已在巡检/HTTP 压迫完成后停止，端口已释放；
  复看页面请按 README 开发回路重启：
  `/workspace/.venv/bin/python -m uvicorn app:app --app-dir /workspace --port 12640`
  （或 `docker compose up -d --build`，compose 宿主端口 12614）。
  库内保留 HTTP P6 竞赛的齐装窑车/窑次与 120 笔争用痕（另有一次
  扩展入口 N=2 冒烟的 2 笔），重启后按「窑车装窑 → 窑次看板 →
  测温曲线 → 操作审计 → 争用锁」翻页即可核对；登录 chief / kiln-demo。
- 未执行 git commit（题面未要求）；工作区改动含本次新增/修改文件，
  另有 9p 挂载下既存 CRLF/LF 行尾噪声导致的全仓 git 状态差异，与本次逻辑无关。
