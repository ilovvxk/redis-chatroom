# 架构与数据架构说明

> 项目：用 Redis 开发一个聊天室网站
> 架构类型：分层单体（Layered Monolith）+ 旁路缓存（Cache-Aside）+ 热冷分层存储（Hot-Cold Tiering）

## 1. 总体架构

```mermaid
flowchart TB
    subgraph 浏览器
        UI[登录页 / 聊天室页面]
    end

    UI -->|HTTP + Cookie chat_token| V[视图层 app/views.py]
    V --> RT[实时服务层<br/>auth_service / realtime_service]
    V --> PS[持久服务层<br/>history_service]

    RT -->|SET/GET/LPUSH/SADD/HSET| R[(Redis 5.0 热区)]
    PS -->|INSERT/SELECT| M[(MySQL 8.0 冷区)]

    RT -->|消息写入| Q[(chat:archive:pending)]
    Q --> AR[归档线程 archiver]
    AR -->|批量 + 幂等 INSERT| M

    M -.->|rebuild_redis.py| R
```

| 层 / 组件 | 必须承担的职责 | 本项目落地 |
| --- | --- | --- |
| 视图层 | 页面渲染、Cookie 下发/读取、表单校验提示 | `app/views.py`、`templates/`、`static/chat.js`；只 import 服务层 |
| 实时服务层 | 昵称占位、令牌签发校验、热窗口读写、刷屏判定、在线集合与心跳 | `auth_service.py`、`realtime_service.py`；只使用 Redis |
| 持久服务层 | 账号落库、消息归档、登录审计、历史分页查询 | `history_service.py`、`archiver.py`；只使用 MySQL |
| 归档机制 | Redis 新增消息批量、幂等写入 MySQL；不改热窗口 | `Archiver` 线程：BRPOPLPUSH + 批量事务 + 幂等键 |
| Redis 热区 | 当前会话、最近 200 条、在线状态、限流标记 | 6 类核心 key + 4 类辅助 key（见第 4 节） |
| MySQL 冷区 | 历史消息、账号、审计日志 | 3 张表，唯一约束 / 时间索引 / 复合索引（见第 3 节） |

### 1.1 架构硬性约束的落实

| 约束 | 落实方式 | 证据 |
| --- | --- | --- |
| A1 视图层无存储客户端 | `app/views.py` 只导入 `app.services`；templates/JS 只发 HTTP | `grep -r "redis\|pymysql" app/views.py` 无结果 |
| A2 “判断 + 写入”单命令 | 登录用 Lua 一次完成昵称占位与在线占位；限流用 `SET NX EX`；令牌用 `SET EX`；热窗口回源用 Lua 原子“判空 + 重建” | `auth_service.py` 的 `_LOGIN_CLAIM_LUA`；`realtime_service.py` 的 `_REBUILD_HOT_LUA` |
| A3 Redis 不是唯一数据源 | 可重建：昵称集合、热窗口；可丢弃：令牌、在线集合、活跃时间、限流标记；权威：账号、全部消息、审计 | 第 5 节 key 表 |
| A4 为什么不能只用 Redis | 唯一性需磁盘级约束兜底；历史翻查需要无限增长 + 分页索引；内存成本随历史线性增长 | 第 7 节 |

## 2. 六条数据流向

### 路径 1：登录

- **触发**：登录页提交昵称（1–32 字符）。
- **经过组件**：视图层 → `auth_service.login` → Redis（Lua）→ MySQL → Redis（令牌）。
- **Redis 写入**：`SADD chat:nicknames`（昵称占用）+ `SADD chat:online`（在线席位），一段 Lua 内完成；随后 `SET chat:token:{token} = 昵称 EX 1800`、`HSET chat:active`。
- **MySQL 写入**：`INSERT INTO accounts ... ON DUPLICATE KEY UPDATE last_login_at`；`INSERT INTO audit_logs(action='login')`。昵称唯一约束是最终裁决。
- **Cookie**：只存随机令牌 `chat_token`，`HttpOnly`、`SameSite=Lax`、`Max-Age=1800`，不存昵称或用户信息。
- **失败分支**：
  - 昵称已在线 → Lua 返回 0，提示“该昵称正在聊天室中”；
  - 账号被禁用 → 回滚在线占位并拒绝；
  - MySQL 不可用 → **降级放行**（Redis 会话可用），写 `chat:health:mysql=down`，页面显示降级横幅；
  - Redis 不可用 → 登录失败（实时层不可降级）。

> 昵称即身份、无密码：离线用户可用原昵称重新登录；账号表始终只有 1 行。在线时同名会被拒绝，因此 10 并发登录只有 1 次成功。

### 路径 2：发送消息

- **触发**：聊天室输入框提交（≤500 字）。
- **顺序**：令牌校验 → 内容校验 → 限流 → 写热窗口 → 写待归档队列 → 返回成功。
- **限流**：`SET chat:spam:{昵称}:{sha1(内容)} 1 NX EX 120`；失败时 `TTL` 返回剩余秒数（429）。
- **热窗口**：事务管道 `LPUSH chat:hot:messages` + `LTRIM 0 199` + `LPUSH chat:archive:pending` + `INCR chat:stats:sent`。
- **返回时机**：Redis 管道执行成功即返回 200，不等 MySQL。
- **归档时机**：后台线程 `BRPOPLPUSH` 取批（最多 20 条），在 1 个事务内插入 MySQL；成功后才从 processing 移除。
- **失败分支**：
  - Redis 不可用 → 发送失败（实时路径必须依赖 Redis）；
  - MySQL 不可用 → 发送仍成功，消息留在 pending，归档线程 2 秒退避重试并置健康标记；
  - 进程被杀 → pending/processing 持久在 Redis（AOF everysec），重启后 processing 自动退回 pending 补写。

### 路径 3：读热消息

- **触发**：进入聊天室、前端 2 秒轮询 `/api/latest`。
- **结构**：`LRANGE chat:hot:messages 0 N-1`（索引 0 为最新），首屏 20 条，轮询最多 200 条再按 `sent_at` 过滤。
- **为空时回源**：Lua 先 `LLEN`，为 0 才把 MySQL 最近 200 条按旧→新 `LPUSH` 并 `LTRIM 0 199`；非 0 直接返回，避免并发回填把新消息覆盖。
- **失败分支**：MySQL 不可用且热窗口为空 → 返回 503/降级提示；热窗口非空则正常展示。

### 路径 4：读历史消息

- **触发**：点击“加载更早的消息”。
- **存储**：只走 MySQL，`anchor_idem` 先在 `messages` 解析主键，然后：
  `SELECT ... WHERE id < anchor_id ORDER BY id DESC LIMIT 21`（21 条用于判断 `has_more`）。
- **分页**：每页 20 条，向前翻；最后一页 `has_more=false`，前端按钮变为“已经到最早一页了”。
- **为什么不能走缓存**：历史深度无上限，缓存要应对任意页码与失效；Redis 只保留 200 条且不保证与 MySQL 完全同步；主键游标分页稳定、无重复无遗漏，直接利用 `PRIMARY` 索引。
- **失败分支**：锚点消息尚未归档 → 409“正在归档，请稍后”；MySQL 不可用 → 503。

### 路径 5：在线用户与登出

- **在线状态**：`SADD chat:online` + `HSET chat:active {昵称: 时间戳}`；客户端每 30 秒心跳，任何已认证请求也会刷新活跃时间与会话 TTL。
- **人数与列表**：`SCARD`/`SMEMBERS` 后再按活跃时间过滤（10 分钟）。
- **超时判定**：维护线程每 30 秒扫描 `chat:active`，删除超过 600 秒的成员，同时 `SREM chat:online`、`HDEL chat:active`。
- **登出清理**：`DEL chat:token:{token}`、`SREM chat:online`、`HDEL chat:active`，并写 `audit_logs(action='logout')`；审计失败只降级，不阻塞登出。
- **失败分支**：MySQL 不可用时登出仍成功（审计缺失，恢复后可补录）。

### 路径 6：故障分支

| 故障 | 现象 | 降级 | 恢复 |
| --- | --- | --- | --- |
| MySQL 停机 | 发送仍 200；登录放行并提示；历史查询 503；归档积压 | 页面降级横幅；消息留在 pending；审计缺失 | MySQL 恢复后归档线程自动重试，积压清零；无需重启应用 |
| Redis 清空 | 所有人令牌失效，跳回登录；在线人数清零 | 热窗口为空时回源 MySQL；昵称集合靠 MySQL 唯一约束兜底 | `python scripts/rebuild_redis.py` 重建昵称集合与最近 200 条，对账差异 0 |
| 发送后进程被杀 | 消息仍在 pending/processing | 不丢（Redis AOF everysec） | 重启时 processing 退回 pending 自动补写 |
| 发送后 Redis 被清空 | 未归档消息丢失 | — | 已归档消息不受影响；丢失窗口见第 6 节 |

## 3. MySQL 表设计

| 表 | 字段（必须项加粗） | 约束 / 索引 |
| --- | --- | --- |
| `accounts` | **nickname**、created_at、last_login_at、status | `UNIQUE uk_nickname(nickname)`（唯一性最终裁决） |
| `messages` | **idem_key、nickname、content、sent_at**、id、user_seq、archived_at | `UNIQUE uk_idem(idem_key)`、`UNIQUE uk_nick_seq(nickname, user_seq)`（昵称+序号复合索引）、`KEY idx_sent_at(sent_at)`、`KEY idx_nick_sent(nickname, sent_at)` |
| `audit_logs` | **nickname、action、ip、created_at**、id | `KEY idx_nick_time(nickname, created_at)`；action 为 `ENUM('login','logout')` |

- `messages.nickname` 冗余存储，读历史不 JOIN 账号表。
- 两库以昵称做逻辑关联，不建外键、不做跨库 JOIN。
- `user_seq` 在归档时由单线程归档器按昵称递增分配；若因故障出现序号冲突，归档器会重新取 `MAX(user_seq)+1` 重试一次。
- 建表脚本：[../sql/01_schema.sql](../sql/01_schema.sql)、[../sql/02_user.sql](../sql/02_user.sql)。

## 4. Redis key 清单

统一前缀 `chat:`，定义集中在 `app/keys.py`。

| key | 类型 | 用途 | 过期策略 | 能否重建 |
| --- | --- | --- | --- | --- |
| `chat:nicknames` | Set | 昵称原子去重 | 不过期 | 能，从账号表全量重建 |
| `chat:token:{token}` | String | 登录态校验（值=昵称） | `EX 1800`，每次请求滑动续期 | 不能，需重新登录 |
| `chat:hot:messages` | List | 最近消息顺序读写 | 不设 TTL，`LTRIM` 控长 200 | 能，从消息表最近 200 条重建 |
| `chat:online` | Set | 在线人数与成员判断 | 定时清理（超过 10 分钟无活动） | 不能，属易失状态 |
| `chat:active` | Hash | 昵称 → 最近活跃时间（Unix 秒） | 定时清理 | 不能，属易失状态 |
| `chat:spam:{昵称}:{sha1}` | String | 重复内容判定 | `EX 120` | 不需要 |
| `chat:archive:pending` | List | 待归档消息（辅助） | 无（消费即删） | 不能，来自发送写入 |
| `chat:archive:processing` | List | 归档中消息（辅助） | 无（成功后删除） | 不能 |
| `chat:health:mysql` | String | MySQL 健康标记（辅助） | `EX 15` | 不需要 |
| `chat:stats:sent` / `archived` | String | 发送 / 归档计数（辅助） | 不设 | 不需要 |

## 5. 缓存与关联方式

1. **读用旁路缓存**：先读 Redis 热窗口；为空才回源 MySQL，且只回填最近 200 条，绝不把全量历史灌回内存。
2. **写用写后异步落库**：请求只写 Redis（热窗口 + pending），归档线程批量写入 MySQL。
   - 收益：发送路径 P95 47–68ms，不随历史量增长；MySQL 抖动不影响发送。
   - 允许的延迟：常态 ≤ 1.2 秒（BRPOPLPUSH 最长 1 秒 + 批量插入），实测平均 111ms、P95 136ms。
3. **关联方式**：昵称逻辑关联，不建外键、不跨库 JOIN；消息表冗余昵称，历史查询不依赖账号表。
4. **幂等**：发送时生成 32 位十六进制幂等键，同时写进 Redis 消息体与 `messages.idem_key` 唯一索引；重复归档触发 1062 错误时直接跳过，崩溃重放不会产生重复消息。

## 6. 一致性与恢复

### 6.1 什么时候会读到旧数据（量化）

| 机制 | 旧数据窗口 | 实测/推导 |
| --- | --- | --- |
| Cache-Aside 热窗口 | 正常运行时 Redis 始终不比 MySQL 旧（先写 Redis，再异步落库）。只有在 Redis 被清空且回源期间正好有新消息到达时，Lua 判空失败会跳过回填，此时热窗口只有新消息，需执行重建脚本补齐 | 只在人工清空 Redis 的故障场景出现；重建脚本执行后差异 0 |
| Cache-Aside 回源 | 回源查询完成后、`LPUSH` 前的极小窗口内，若正好有消息写入，Lua 判空会失败并放弃回填，不会产生乱序 | 由 Lua 原子性保证，无需锁 |
| Write-Behind 归档 | MySQL 落后 Redis 的时长 = 归档延迟；这期间访问历史页看不到刚发送的消息；若锚点消息尚未落库，历史接口返回 409 | 实测平均 111ms、P95 136ms、最大 140ms；N3 阈值 3s |

### 6.2 消息丢失窗口

- **普通进程被杀**：0 条丢失。消息在 Redis 的 pending/processing 队列中，AOF `everysec` 持久化；重启后 processing 自动退回 pending。
- **Redis 被 `FLUSHALL`**：丢失“尚未归档”的消息。上限约为最近 1.2 秒的发送量（归档延迟上限）；已归档消息不受影响。
- **Redis 主机断电（AOF everysec）**：最多丢失最近 1 秒的写入。
- **MySQL 停机**：0 条丢失（消息在 Redis 队列中排队，恢复后自动补写）。

### 6.3 恢复步骤与验收

```powershell
# Redis 被清空后
.\.venv\Scripts\python scripts\rebuild_redis.py       # 重建昵称集合 + 最近 200 条
.\.venv\Scripts\python scripts\consistency_check.py   # 对账：差异 0
```

`recovery_demo.py` 的实测结果：清空后会话立即失效（页面 302、接口 401），重建 24 个昵称与最近 200 条，昵称差异 0、热窗口顺序一致、差异条数 0。
`consistency_result.json` 显示 1573 条消息时，`chat:stats:sent = 1573`、`archived = 1573`、MySQL 计数 = 1573，pending/processing 均为 0。

## 7. 为什么不能只用 Redis（A4）

1. **唯一性约束**：Redis Set 只能保证“运行期间”的唯一；清空/丢失后无法自证，且没有类似唯一索引的事务级裁决。MySQL `uk_nickname` 是最终裁决，实测重建后账号表 24 行、昵称集合 24 个，差异 0。
2. **历史翻查**：当前已有 1573 条消息，若长期运行会无限增长；Redis List 只能保存最近 200 条，深分页需要主键游标与稳定索引，MySQL 的 `PRIMARY` / `idx_sent_at` 直接支持，缓存任意历史页既不经济也无法保证不重不漏。
3. **内存成本**：200 条热消息 + 24 个昵称 + 在线状态共占用约 **968KB** Redis 内存；若把 1573 条历史全部放入 Redis，内存随消息量线性增长，128MB 上限下会触发淘汰，且 Redis 内存单价远高于磁盘。
4. **附加理由**：审计日志需要长期留存与按昵称+时间检索；Redis 无跨 key 事务与复杂查询能力，不适合作为审计与账号的权威存储。

## 8. 容量与内存控制

- 热窗口硬上限 200 条（`LTRIM 0 199`），与历史总量无关。
- 令牌 30 分钟滑动过期，在线集合上限为房间人数（≤50），限流 key 120 秒过期。
- Redis 配置 `maxmemory 128mb` + `volatile-lru`：只淘汰带 TTL 的 key，保护不设过期时间的热窗口与昵称集合。
- 实测 1573 条历史消息时，Redis `used_memory_human = 967.94K`，热窗口 200 条。

## 9. 关键实现位置

| 能力 | 文件 |
| --- | --- |
| 登录 Lua（昵称 + 在线原子占位） | [app/services/auth_service.py](../app/services/auth_service.py) |
| 限流 `SET NX EX`、热窗口、在线状态 | [app/services/realtime_service.py](../app/services/realtime_service.py) |
| 历史游标分页 | [app/services/history_service.py](../app/services/history_service.py) |
| 批量幂等归档与崩溃恢复 | [app/services/archiver.py](../app/services/archiver.py) |
| 在线超时清理 | [app/services/maintenance.py](../app/services/maintenance.py) |
| 视图与 Cookie | [app/views.py](../app/views.py) |
| 前端轮询、历史加载、心跳 | [static/chat.js](../static/chat.js) |
| 重建脚本 | [scripts/rebuild_redis.py](../scripts/rebuild_redis.py) |
