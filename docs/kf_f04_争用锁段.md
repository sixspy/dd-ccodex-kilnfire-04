# kilnfire-04 · 争用锁段（单独起笔分册）

> 本分册只记「齐装起烧互斥」争用段。按题面要求，本段内容**不写入取舍册正文**；
> 取舍册只记录甲路径抉择与同事务边界（`docs/kf_f04_取舍册.md`）。

## 占位键（逐字钉死）

```
齐装起烧互斥
```

- 代码常量：`backend/locks_svc.START_MUTEX_KEY = "齐装起烧互斥"`；
  `backend/firing_svc.START_MUTEX_KEY` 与其同源（注释逐字保留键名）。
- 测试与脚本以同一字面量对读：`tests/kf_f04_race_start.py`、
  `scripts/race_kf_f04_cart.py`、`frontend/js/views/locks_board.js`。

## 机制（锁争用服务 `backend/locks_svc.py`）

1. `elect_start_holder(conn, key, actor, ttl=60)`：以 `BEGIN IMMEDIATE`
   把「查活占位 →  upsert 占键」压成一个 SQLite 写事务；活占位未过期则
   选举失败（`acquired=False`），否则写入/代次递增 `lock_holders` 并提交。
   遇 `database is locked` 有限退避重试。
2. `record_contention_trace(conn, key, actor, result)`：向
   `contention_traces` 落一笔 `won`/`lost` 并提交（同样带锁重试）。
3. `release_start_mutex(conn, key, actor)`：`BEGIN IMMEDIATE` 下仅删除
   自己名下的占位行，赛后无残留。
4. 起烧口 `firing_svc.start_firing` 的争用记账口径（**每路尝试恰一笔痕**）：
   - 选举失败（活锁被占）→ 记 `lost`，返回 409
    「齐装起烧互斥……本会话仅留起烧争用痕，正式窑次位禁写」；
   - 选举成功且甲路径事务落戳成功 → 记 `won`（全轮唯一）；
   - 选举成功但在状态闸发现正式戳已被他路落下（晚到重复起烧）→
     记 `lost`，返回 409；
   - 因齐装/空桩等业务闸被拒（非争用）→ 不记争用痕，甲事务回滚、
     正式位零落笔。
   - 所有当选会话在 `finally` 释放占位。

## 败方纪律

- 败方会话只允许在 `contention_traces` 留 `lost` 争用痕；
  `firings`（窑次主表）、`kilns`（窑炉状态）、`audit_events` 的
  `firing.start` 正式戳一律禁写。
- 互斥与甲路径事务衔接：起烧事务同样使用 `BEGIN IMMEDIATE`，避免
  「先读快照、后升级写锁」与争用占位事务形成锁升级死锁（P6=120 实测
  曾复现 winner `database is locked`，改 IMMEDIATE + 重试后归零）。

## 并发脚本

- 入口：`scripts/race_kf_f04_cart.py`（主实现）与无扩展名入口
  `scripts/race_kf_f04_cart`（launcher，两种调用方式均可）。
- `--mode inproc`：临时库 + 线程直调烧成服务，默认 `--requests 120`；
- `--mode http --base-url http://127.0.0.1:12640`：真实 HTTP 并发，
  脚本自建齐装窑车（8 层逐层明细）与专用窑次，三会话
  chief/firer/inspector 轮替令牌，Barrier 齐发。
- P6 压迫目标 **>110**，档位 120；验收断言：恰 1 路 200、其余全 409、
  0 逃逸异常、`firing.start` 审计恰 1 笔、账册 `won=1 / lost=N-1`、
  赛后 `lock_holders` 为空。

## 实测留痕（2026-12-02）

- 修复前红态脚本（inproc 120）：成功 120、`firing.start` 审计 120、
  争用痕 0 —— 无锁双成的账实分叉，退出码 1。
- 修复后 inproc 120：成功 1（firer）、409 拒绝 119、逃逸 0；
  账册 `won=1 lost=119 total=120`；审计 1；holder 0；13 项检查全 PASS。
- 修复后对在跑服务 HTTP 120（本地库路径 `data/kilnfire.db`）：
  成功 1（inspector，窑次 `KF04-RACE-FIRE-1202004447` / 窑车位号
  `KF04-RACE-1202004447`）、409×119、逃逸 0、耗时 4.47s、审计 1；
  库内专账复核 `lost=119 / won=1`，holder 0。
- 原子占位原语直测：24 线程同抢一键且胜者持锁到整轮结束，恰 1 个
  acquired、23 条 lost、占位行唯一且属胜者。
