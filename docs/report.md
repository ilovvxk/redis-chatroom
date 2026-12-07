# 实训报告：用 Redis 开发一个聊天室网站

| 项目 | 内容 |
| --- | --- |
| 项目名称 | 用 Redis 开发一个聊天室网站 |
| 实训学时 | 24 课时 |
| 架构类型 | 分层单体 + 旁路缓存（Cache-Aside）+ 热冷分层（Hot-Cold Tiering） |
| 技术栈 | Python 3.13、Flask 3.1、Redis 5.0.14、MySQL 8.0、redis-py、PyMySQL、DBUtils |
| 运行地址 | <http://127.0.0.1:5000> |
| 代码仓库 | <https://github.com/ilovvxk/redis-chatroom> |
| 代码与设计 | `README.md`、`docs/architecture.md`、`docs/evidence/*.json` |

## 摘要

本实训实现了一个 50 人以内的内部聊天室。系统把“实时状态”和“持久事实”拆成两条路径：昵称占位、会话令牌、最近 200 条消息、在线集合与限流标记放在 Redis；账号、全量消息与审计日志放在 MySQL。Redis 只作为可从 MySQL 重建的加速层，MySQL 是不可替代的权威层。围绕这一分工，重点解决了昵称并发唯一、重复内容限流、热窗口控长、写后异步归档、历史游标分页、Redis 清空重建与 MySQL 停机降级七个问题。最终 F1–F7 全部通过，发送接口 P95 为 47–68ms，消息落库 P95 为 136ms，清空 Redis 后重建对账差异为 0。

## 一、项目概述

### 1.1 背景与问题

聊天室看似简单，但同时包含两类完全不同的数据需求：

- **实时状态**：谁在线、最近说了什么、这个昵称有没有被占用、这条内容是不是刚刚发过。特点是高频、短命、可丢、要求毫秒级。
- **持久事实**：账号、全部历史消息、登录登出审计。特点是低频、长期、不可丢、需要分页与检索。

如果把两者都压在 Redis，内存会随历史无限增长，清空即全丢，唯一性与审计也缺少最终裁决；如果都压在 MySQL，每次发送和在线判定都要落盘，延迟和并发成本不可接受。因此本项目采用双库：Redis 承担热区与实时判定，MySQL 承担冷区与持久事实。

### 1.2 能力目标

1. 划清“实时状态”与“持久事实”的边界，明确哪些数据必须进 MySQL、哪些可只留 Redis、哪些可丢弃。
2. 说明旁路缓存与写后异步落库分别在什么条件下读到旧数据，并给出量化结论。
3. 在 Redis 被清空、MySQL 不可用两种故障下给出降级与恢复方案，并用脚本证明恢复结果。
4. 掌握 Redis 五类基础数据结构、连接池、过期策略、内存上限与淘汰策略、持久化机制，以及并发竞态的分析与验证方法。

## 二、需求与验收

### 2.1 功能需求

| 编号 | 需求 | 验收结果 |
| --- | --- | --- |
| F1 | 昵称 1–32 字符；重复昵称拒绝并提示 | PASS：10 线程并发同名登录仅 1 次成功，账号表 1 行 |
| F2 | 30 分钟无操作需重新登录 | PASS：删除令牌后访问 `/chat` 返回 302 跳登录页 |
| F3 | 进入聊天室显示最近 20 条 | PASS：造 30 条后首屏渲染 20 条 |
| F4 | 单条 ≤500 字；同昵称 120 秒内重复内容被拒并提示剩余秒数 | PASS：第二次返回 429，剩余 120 秒；501 字返回 400，500 字成功 |
| F5 | 在线人数与昵称列表；登出消失；10 分钟无活动离线 | PASS：双用户进出、登出审计、强制超时清理均验证通过 |
| F6 | 每页 20 条，向前翻，到最早一页有提示 | PASS：332 条共 16 页，无重复无遗漏，末页提示“已经到最早一页了” |
| F7 | 热窗口 ≤200 条，更早消息只能从 MySQL 查 | PASS：发送 300 条后 `LLEN=200`，全部历史可翻查 |

### 2.2 非功能需求

| 编号 | 指标 | 实测结果 |
| --- | --- | --- |
| N1 | 并发下昵称唯一、限流准确 | 10 线程 × 10 轮：每轮登录成功 1 次、重复内容接受 1 条拒绝 9 条，全部 PASS |
| N2 | 发送接口 P95 ≤100ms，且不随历史增长 | 空库 P95 67.48ms；累计 1000 条后 P95 47.38ms |
| N3 | 消息发送到出现在 MySQL ≤3s | 平均 111.4ms，P95 136.0ms，最大 139.9ms |
| N4 | 清空 Redis 可脚本重建，恢复后与 MySQL 一致 | 会话失效（302/401），重建 23 个昵称 + 200 条热消息，差异 0 |

## 三、系统架构设计

### 3.1 分层与职责

```mermaid
flowchart LR
    B[浏览器] --> V[视图层 Flask]
    V --> R[实时服务层]
    V --> P[持久服务层]
    R --> Redis[(Redis 热区)]
    P --> MySQL[(MySQL 冷区)]
    Redis --> A[归档线程]
    A --> MySQL
    MySQL --> S[重建脚本]
    S --> Redis
```

| 层 / 组件 | 职责 | 本项目实现 |
| --- | --- | --- |
| 视图层 | 渲染、Cookie、表单提示 | `app/views.py`、`templates/`、`static/chat.js`，不导入任何存储客户端 |
| 实时服务层 | 昵称占位、令牌、热窗口、限流、在线与心跳 | `auth_service.py`、`realtime_service.py`，只读写 Redis |
| 持久服务层 | 账号、归档、审计、历史分页 | `history_service.py`，只读写 MySQL |
| 归档机制 | 批量、幂等落库，不改热窗口 | `archiver.py` 后台线程 |
| Redis 热区 | 会话、最近 200 条、在线、限流 | 6 类核心 key + 辅助 key |
| MySQL 冷区 | 历史消息、账号、审计 | 3 张表与唯一/复合/时间索引 |

### 3.2 架构约束的落实

- **A1 视图层零存储客户端**：视图只调用 `app.services`；页面通过 HTTP 接口拿数据。`views.py` 中没有 `import redis` 或 `import pymysql`。
- **A2 判断与写入合并为单命令**：
  - 登录：一段 Lua 同时 `SADD chat:nicknames` 与 `SADD chat:online`，返回“是否抢到在线席位”；
  - 限流：`SET chat:spam:{昵称}:{sha1} 1 NX EX 120`；
  - 令牌：`SET chat:token:{token} 昵称 EX 1800`；
  - 热窗口回源：Lua 原子执行“`LLEN==0` 才回填最近 200 条”，避免先读后写。
- **A3 Redis 不是唯一数据源**：可重建（昵称集合、热窗口）、可丢弃（令牌、在线集合、活跃时间、限流标记）、权威（账号、全量消息、审计）在 key 清单中逐项标注。
- **A4 为什么不能只用 Redis**：见第八章 8.3 的量化对比。

## 四、数据架构

### 4.1 MySQL 表与约束

| 表 | 关键字段 | 约束 / 索引 |
| --- | --- | --- |
| `accounts` | nickname、created_at、last_login_at、status | `UNIQUE uk_nickname(nickname)` |
| `messages` | idem_key、nickname、user_seq、content、sent_at、archived_at | `UNIQUE uk_idem`、`UNIQUE uk_nick_seq(nickname, user_seq)`、`KEY idx_sent_at`、`KEY idx_nick_sent` |
| `audit_logs` | nickname、action（login/logout）、ip、created_at | `KEY idx_nick_time(nickname, created_at)` |

两库用昵称做逻辑关联，不建外键、不跨库 JOIN；`messages` 冗余昵称，历史查询不需要关联账号表。幂等键在 Redis 消息体与 MySQL 唯一索引中共用同一值。

### 4.2 Redis key 清单

| key | 类型 | 用途 | 过期策略 | 能否重建 |
| --- | --- | --- | --- | --- |
| `chat:nicknames` | Set | 昵称原子去重 | 不过期 | 能，从账号表重建 |
| `chat:token:{token}` | String | 登录态 | 30 分钟滑动过期 | 不能，需重新登录 |
| `chat:hot:messages` | List | 最近 200 条 | 靠 `LTRIM` 控长 | 能，从消息表最近 200 条重建 |
| `chat:online` | Set | 在线人数与成员 | 定时清理 | 不能，易失 |
| `chat:active` | Hash | 昵称 → 最近活跃时间 | 定时清理 | 不能，易失 |
| `chat:spam:{昵称}:{sha1}` | String | 重复内容判定 | 120 秒 | 不需要 |
| `chat:archive:pending` / `processing` | List | 待归档 / 归档中 | 消费即删 | 不能 |
| `chat:health:mysql` | String | 降级标记 | 15 秒 | 不需要 |

### 4.3 六条数据流（摘要）

1. **登录**：视图 → 服务层 → Redis Lua 占昵称与在线席位 → MySQL `INSERT ... ON DUPLICATE KEY` 与登录审计 → Redis 发令牌 → Cookie 存随机令牌。MySQL 不可用时降级放行并打健康标记；昵称在线时拒绝。
2. **发送**：令牌校验 → 内容校验 → `SET NX EX` 限流（失败返回剩余秒数）→ 事务管道写热窗口（`LPUSH`+`LTRIM`）、pending 队列与发送计数 → 立即返回 200。归档线程随后最多 20 条一批落库。
3. **读热消息**：`LRANGE` 读 0–19（轮询最多 200）；为空才用 Lua 从 MySQL 回源最近 200 条，且只回填 200 条。
4. **读历史**：只走 MySQL，`anchor_idem` 解析主键后 `WHERE id < anchor ORDER BY id DESC LIMIT 21`；最后一页 `has_more=false`。缓存不参与深分页。
5. **在线与登出**：`SADD online` + `HSET active`，30 秒心跳；维护线程每 30 秒清理超过 10 分钟的成员；登出删令牌、移出在线集合并写审计。
6. **故障分支**：MySQL 停机时发送照常、页面提示、历史 503、归档重试；Redis 清空时会话失效、热窗口回源、执行重建脚本后差异 0。

## 五、关键实现

### 5.1 昵称并发唯一

```lua
local claimed = redis.call('SADD', KEYS[1], ARGV[1])   -- chat:nicknames
local online  = redis.call('SADD', KEYS[2], ARGV[1])   -- chat:online
return {online, claimed}
```

Redis 侧一段脚本完成占位，并发 10 个请求中只有一个能同时拿到在线席位；随后 MySQL 的 `uk_nickname` 做最终裁决。Redis 被清空后，即使昵称集合为空，重复账号也不会被创建（`ON DUPLICATE KEY UPDATE`）。

### 5.2 重复内容限流

```python
digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
if not r.set(keys.spam(nickname, digest), "1", nx=True, ex=120):
    ttl = r.ttl(keys.spam(nickname, digest))   # 返回剩余秒数
    raise SpamError(ttl)
```

“检查是否重复 + 写入标记”是一条 `SET NX EX`，并发下只有 1 条能成功；实测 10 线程同时发送同一内容，恰好 1 条 200、9 条 429，剩余秒数为 120。

### 5.3 热窗口控长与原子回源

发送时事务管道执行 `LPUSH`、`LTRIM 0 199`、`LPUSH pending`、`INCR sent`。读时若列表为空，由 Lua 判空后把 MySQL 最近 200 条按旧→新 `LPUSH`，再裁剪到 200 条；判空与写入在同一个脚本内完成，避免并发回填把新消息挤掉。

### 5.4 批量、幂等、可恢复的归档

- `BRPOPLPUSH pending processing` 原子取出一条，再批量取到 20 条；
- 单事务插入 MySQL，`idem_key` 唯一索引冲突（1062）视为已归档直接跳过；
- 成功后才从 processing 删除；
- 启动时把 processing 残留全部退回 pending，实现“进程被杀不丢消息”；
- MySQL 不可用时整批退回 pending，2 秒退避重试，并写健康标记触发页面降级提示。

### 5.5 历史游标分页

`WHERE id < anchor_id ORDER BY id DESC LIMIT 21`，多取 1 条判断 `has_more`。锚点来自当前页面最旧一条消息的幂等键，先在 MySQL 解析主键；不会重复也不会跳过。若消息仍在归档队列，接口返回 409 并提示稍后重试，这正好暴露了写后异步的短暂窗口。

### 5.6 重建

`scripts/rebuild_redis.py` 从 `accounts` 全量重建 `chat:nicknames`，从 `messages` 最近 200 条重建热窗口，并逐项对账：昵称集合对称差、热窗口条数与顺序。脚本不触碰令牌、在线集合、活跃时间与限流标记，因为后四者属于易失状态。

## 六、测试过程与结果

### 6.1 功能验收（F1–F7）

执行 `python scripts/acceptance_test.py`（会先清理测试数据），输出：

```
[F1] PASS 10 并发同名登录仅 1 次成功，账号表 1 行 成功=1 账号行数=1
[F2] PASS 删除令牌后访问聊天室跳回登录页 登录=302 聊天室=200 删令牌后=302
[F3] PASS 造 30 条数据后首屏显示最近 20 条 渲染条数=20
[F4] PASS 500 字上限 + 120 秒重复内容限流并提示剩余秒数 首条=200 重复=429 剩余=120 501字=400 500字=200
[F5] PASS 在线列表进出、登出清理与 10 分钟无活动离线 登出前含A/B=True 登出后A消失=True 审计=1 超时清理=True
[F6] PASS 历史游标分页不重不漏、每页 20 条、到最早一页有提示 页数=16 每页条数=[20, 20, ...] 重复=False 遗漏=False 最早页提示=True
[F7] PASS 300 条后热窗口仍为 200 条，更早消息可从 MySQL 翻查 热窗口=200 MySQL 总数=332 全部可翻查=True
```

原始结果见 `docs/evidence/acceptance_result.json`。

### 6.2 并发正确性（N1）

`python scripts/concurrency_test.py --rounds 10 --threads 10`：

- 登录竞态 10 轮：每轮 10 线程同时登录同一昵称，成功数均为 1，账号表行数均为 1；
- 限流竞态 10 轮：每轮 10 线程同时发送相同内容，接受 1 条、拒绝 9 条，提示剩余 120 秒；
- 反向校验 10 轮：10 线程发送 10 条不同内容，全部成功，说明限流没有误杀。

证据：`docs/evidence/concurrency_result.json`。

### 6.3 响应时间（N2）

| 阶段 | 样本 | 平均 | P95 | 最大 |
| --- | --- | --- | --- | --- |
| 空库 | 50 | 36.13ms | 67.48ms | 380.21ms |
| 批量写入 1000 条 | 1000 | 34.50ms | 74.09ms | 470.23ms |
| 1000 条历史后复测 | 50 | 29.97ms | 47.38ms | 102.43ms |

发送路径只写 Redis，P95 未随历史量增长，满足 ≤100ms。证据：`docs/evidence/latency_result.json`。

### 6.4 落库时延（N3）

20 条消息从发送到可查询到 MySQL：平均 111.4ms、P95 136.0ms、最大 139.9ms，远低于 3 秒阈值。证据：`docs/evidence/archive_latency_result.json`。

### 6.5 对账（N4 前置）

`python scripts/consistency_check.py`：

```
MySQL 消息总数：1568
Redis 热窗口：200 条，顺序一致=True，差异=0
归档队列：pending=0 processing=0
计数器：sent=1568 archived=1568
昵称集合差异：MySQL 独有=[] Redis 独有=[]
结论：PASS
```

### 6.6 清空 Redis 恢复（N4）

`python scripts/recovery_demo.py`：清空后 `dbsize=0`，原会话访问页面 302、接口 401；执行重建后恢复 23 个昵称与最近 200 条消息，昵称差异 0、热窗口顺序一致、差异 0。证据：`docs/evidence/recovery_result.json`。

## 七、故障演练

### 7.1 MySQL 不可用

演练方法：以 `MYSQL_PORT=3307`（不存在的实例）启动第二个应用进程（5001 端口），模拟 MySQL 停机。

结果（`docs/evidence/degrade_result.json`）：

| 动作 | 结果 |
| --- | --- |
| 登录 | 302 成功进入（降级放行） |
| 聊天室页面 | 200，显示“MySQL 暂不可用…”降级横幅 |
| 发送消息 | 200，消息进入 Redis 与 pending 队列 |
| 历史查询 | 503，明确返回降级错误 |

恢复：MySQL 恢复后归档线程自动重试积压消息，页面健康标记 15 秒内消失，无需重启应用。

### 7.2 Redis 被清空

现象：所有令牌与在线状态丢失，用户被跳回登录页；热窗口为空时读接口尝试回源 MySQL。
恢复：`rebuild_redis.py` 从 MySQL 重建昵称集合与最近 200 条，`consistency_check.py` 对账差异为 0。令牌、在线集合、活跃时间、限流标记按设计不恢复（可丢弃）。

### 7.3 发送后进程被杀

消息在 Redis 的 pending 或 processing 队列中；AOF `everysec` 持久化；应用重启时把 processing 全部退回 pending 自动补写。实测通过“归档中断后重试”路径验证：重启后 pending/processing 清零、总条数与发送数一致。

### 7.4 丢失窗口量化

| 故障 | 最多丢多少 | 依据 |
| --- | --- | --- |
| 进程被杀 | 0 条 | 消息在 Redis 队列，AOF 每秒刷盘，重启回补 |
| Redis 被清空 | 最近约 1.2 秒未归档的消息 | 归档延迟上限 ≈ 1 秒轮询 + 批量插入；实测 P95 136ms |
| Redis 主机断电 | 最近 1 秒写入 | `appendfsync everysec` |

## 八、一致性与容量分析

### 8.1 旧数据窗口

- **旁路缓存**：正常运行时 Redis 总是先于 MySQL 收到新消息，因此热窗口不会比 MySQL 旧；只有人工清空 Redis 后回源期间恰好有新消息到达时，Lua 判空会跳过回填，需要执行重建脚本补齐（演练中已验证）。
- **写后异步**：历史页可能落后发送最多约 1.2 秒；若翻页锚点尚未归档，接口返回 409。实测归档 P95 136ms，远小于 3 秒要求。

### 8.2 内存控制

- 热窗口硬上限 200 条，与历史总量解耦；
- 令牌 30 分钟过期，限流 key 120 秒过期，在线集合上限为房间人数；
- Redis `maxmemory 128mb` + `volatile-lru`，只淘汰带 TTL 的 key，保护热窗口与昵称集合；
- 实测 1573 条历史时 Redis 占用 967.94KB，热窗口 200 条。

### 8.3 为什么不能只用 Redis（对比结论）

| 维度 | 只用 Redis | 本项目双库 |
| --- | --- | --- |
| 唯一性 | 内存态 Set，清空/故障后无最终裁决，无事务级唯一约束 | MySQL `uk_nickname` 兜底，重建后可验证 23 行一致 |
| 历史翻查 | 只保留 200 条；全量保存则无限增长，深分页无索引 | MySQL 主键游标分页，1573 条查询稳定 |
| 内存成本 | 1573 条约 968KB 仅热区，全量存 Redis 随消息线性增长，128MB 下会淘汰 | 历史在磁盘，Redis 恒定 ≈1MB |
| 审计与查询 | 无跨 key 事务、无复杂检索 | 审计表按昵称+时间索引长期留存 |

## 九、问题与解决

1. **redis-py 8 与 Redis 5.0 的 RESP3 握手**：客户端默认发 `HELLO`，Redis 5 不支持，日志告警。解决：连接配置固定 `protocol=2`。
2. **测试脚本读不到新写入的数据**：PyMySQL 默认非自动提交，长连接处于 REPEATABLE READ 快照。解决：验收脚本连接改为 `autocommit=True`。
3. **应用账号无 `DROP` 权限**：`TRUNCATE` 报 1142。解决：测试清理改用 `DELETE FROM`，生产权限仍保持最小化。
4. **热窗口回源的并发覆盖**：先查 MySQL 再 `LPUSH` 会把并发新消息挤到尾部后被裁剪。解决：用 Lua 在 Redis 内原子判断空列表并回填，非空直接跳过。
5. **重复归档**：进程在“插入成功、删除 processing 前”被杀会重放。解决：幂等键唯一索引 + 1062 跳过，重放不产生重复行。
6. **Windows 便携版 Redis 进程管理**：直接以后台进程启动比 `Start-Process` 更稳定，启动脚本中已固化；退出时 AOF/RDB 保留在 `tools/redis/data`。

## 十、总结与改进方向

本项目完成了从实时判定到持久归档的完整闭环：Redis 负责“快”和“可丢”，MySQL 负责“准”和“不丢”，二者通过幂等键与昵称逻辑关联，不引入分布式事务。F1–F7 全部通过，N1–N4 均有脚本与 JSON 证据支撑。

可改进方向：

- 单机归档线程可扩展为多消费者 + 消费组（Redis Streams）以提升吞吐；
- 令牌可改为 HMAC 签名，减少 Redis 查询；
- 前端轮询可替换为 WebSocket/SSE，进一步降低延迟与无效请求；
- 增加消息内容敏感词过滤与更细粒度的限流（按 IP、按频率）。

## 附录 A：复现步骤

```powershell
mysql -u root -p < sql/01_schema.sql
mysql -u root -p < sql/02_user.sql
powershell -ExecutionPolicy Bypass -File scripts/start_redis.ps1
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File scripts/start_web.ps1
```

## 附录 B：证据索引

| 文件 | 内容 |
| --- | --- |
| `docs/evidence/acceptance_result.json` | F1–F7 逐项结果 |
| `docs/evidence/concurrency_result.json` | N1 并发登录与限流 10 轮明细 |
| `docs/evidence/latency_result.json` | N2 空库/1000 条后 P95 |
| `docs/evidence/archive_latency_result.json` | N3 20 条落库时延明细 |
| `docs/evidence/consistency_result.json` | 热窗口/昵称/队列/计数器对账 |
| `docs/evidence/recovery_result.json` | 清空 Redis 后会话失效与重建差异 |
| `docs/evidence/degrade_result.json` | MySQL 不可用降级表现 |

## 附录 C：D4 截图清单

1. Trae 编辑器 + 内置终端运行验收脚本的截图；
2. 源代码管理面板中提交记录；
3. GitHub 仓库首页（README 与目录）；
4. 与 AI 的关键对话记录（需求拆解、RESP3 兼容问题排查）。

### 迭代与推送记录

| 推送 | 内容 |
| --- | --- |
| 第 1 次 | 初始化分层代码、SQL、页面、验证脚本与首轮验收证据（8 个提交） |
| 第 2 次 | 简化 D4 提交说明，补充仓库地址与截图清单 |
| 第 3 次 | 报告补充代码仓库地址与迭代、推送记录 |
