# kilnfire-04 · 取舍册（齐装与起烧落窑次）

- 题号：kilnfire-04
- 领域 / 细项：其它垂类 · 工艺窑业 · 窑车齐装与起烧
- 能力主链：**窑车未齐装禁起烧落窑次**
- 当班锁定时间：2026-12-02（本枪当班，不许另开旁路）

## 一、事故口径

窑车编组（装窑边 `loading_lines` 层位明细）仍缺席烧成口时，正式起烧戳
（`firings.state='firing'`、`kilns.status='firing'`、`audit_events` 的
`firing.start`）却已落下 —— 账实分岔：装窑边无齐套记录，窑次主表却有正式起烧。

复现夹具：`fixtures/seed.json` 种子草稿窑次 `F-2024-1108`（id=2）绑窑车
`C-02`（8 层），装窑边无一笔明细（`loading_lines` 表尚未懒建），接通测温仪/
湿度两空桩后，修复前 `POST /api/firings/2/start` 返回 200 并落正式戳。

## 二、两路取舍（只能择定其一，禁止交叉混写）

题面给了两条候选路径：

- **甲路径（同事务捆扎）**：把「齐装校验」和「正式窑次落表/起烧戳」捆在
  同一事务；齐装不通过则事务回滚，正式窑次位零落笔。
- **乙路径（影子草案 + 原子升正）**：未齐装只进影子起烧草案，正式窑次位
  升正前保持空白，齐装后再原子升正。

**本枪择定：甲路径。** 理由：

1. 题面反复钉死的验收口径是「缺编组不得落起烧戳，装窑边与窑次主表
   **同事务对数**」「不齐装则正式窑次零落笔」—— 这正是甲的事务边界；
2. 本仓已有甲路径范式可对齐：曲线封存 `curve_svc.seal_curve` 即
   「持锁 + 校验 + 封存戳 + 审计」同一连接单事务提交、失败回滚；
3. 乙路径需要新增影子起烧草案表与升正迁移，属于另开旁路，与
   「本枪锁死当班不许另开旁路」冲突，且会与既有 `shadow_*` 机制的用途
   （曲线改点、检选影子）混淆。

**禁止事项**：不在起烧链路里引入影子起烧表/双写；不允许前端角标或
`carts.status='loaded'` 代替齐装；不允许只在前端或只在单一接口做点状
校验救场。

## 三、甲路径的事务边界（本次实现口径）

1. **齐装判定（窑车装窑服务侧闸）**：`backend/cart_svc.evaluate_cart_ready`
   在同一连接内对读 `carts` 主档与 `loading_lines` 装窑边：
   `required_tiers = carts.shelf_tiers`；`covered_tiers` 为有正件数明细的
   层位；`missing_tiers` 为缺层；`ready = 有明细且无缺层`。
   `carts.status` 角标不参与判定。另提供 `GET /api/carts/{id}/readiness`
   与 `GET /api/carts` 列表内嵌齐装结论，供窑车装窑页对读。
2. **起烧落戳（烧成服务侧闸）**：`backend/firing_svc.start_firing` 在
   `BEGIN IMMEDIATE` 写事务内按 `firings.cart_id` 同窗读取窑次主表 →
   空桩闸（测温/湿度）→ 调用窑车装窑服务齐装闸 → 全部通过才写
   `firings.state='firing'`、翻 `kilns.status='firing'`、写
   `firing.start` 审计，单次提交；任一闸不过 `rollback`，正式位零落笔。
   遇 SQLite `database is locked` 整段重试（失败必回滚，可安全重放）。
3. **看板投影**：`GET /api/firings` 每行返回 `cart_ready / fire_ready /
   missing_tiers / blockers`，`fire_ready` 是「状态可起烧 ∧ 齐装 ∧ 两空桩
   接通」的合取；窑次看板页据此渲染真红/真绿并禁用未齐装的起烧钮。
4. **联查方向**：齐装结论沿 `firings.cart_id → carts.id →
   loading_lines.cart_id` 跨表联查，绑定车之外的窑车登满不能顶替
   （有专测 `test_cross_table_join_follows_firing_bound_cart_not_any_loaded_cart`）。

## 四、与争用段的分册关系

并发起烧的占位互斥与争用痕属于**争用段**，按题面要求单独起笔、另册记录：
见 `docs/kf_f04_争用锁段.md`。本取舍册正文不展开该段键名与痕迹细节；
两段在代码里的连接点只有 `firing_svc.start_firing` 的调用顺序，
甲路径事务边界不受争用段记账方式影响。

## 五、验收驱动（见红才动刀）

- 先写三册红测：`tests/kf_f04_cart_ready.py`（甲：未齐装不得落 formal 戳）、
  `tests/kf_f04_mirage_fire.py`（乙：看板不得假绿）、
  `tests/kf_f04_race_start.py`（争用：抢键不得双成 + P6>110）。
- 修复前红态：三册 **14 failed / 2 passed**（2 个通过项为齐装正控与脚本
  存在性检查，本应一直通过）；`scripts/race_kf_f04_cart.py` P6=120 修复前
  跑出 **120 路全成、120 笔 firing.start 审计、0 争用痕**，退出码 1。
- 修复后：三册 **16 passed**；全量 `pytest` **21 passed**（含原 smoke 5）；
  脚本 inproc P6=120 十三项检查全过、退出码 0；对在跑服务的 HTTP P6=120
  同样 1 成 119 拒、0 逃逸。详见 `docs/kf_f04_巡检与验收记录.md`。
