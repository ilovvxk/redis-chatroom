# Redis 聊天室（Flask + Redis 5 + MySQL 8）

一个面向 50 人以内团队的内部聊天室：昵称登录、最近消息、在线人数、重复内容限流、历史翻页。
采用**分层单体 + 旁路缓存（Cache-Aside）+ 热冷分层（Hot-Cold Tiering）**：
Redis 承担实时状态与热数据，MySQL 承担账号、消息归档与审计等持久事实。

## 架构一览

```mermaid
flowchart LR
    B[浏览器<br/>Cookie: chat_token] --> V[视图层<br/>Flask 模板 + 静态资源]
    V --> R[实时服务层<br/>昵称/令牌/热窗口/限流/在线]
    V --> P[持久服务层<br/>账号/归档/审计/历史分页]
    R --> Redis[(Redis 热区<br/>6 类 key)]
    P --> MySQL[(MySQL 冷区<br/>accounts/messages/audit_logs)]
    Redis -. pending 队列 .-> A[归档线程<br/>批量 + 幂等]
    A --> MySQL
    MySQL -. 重建脚本 .-> Redis
```

| 层 | 职责 | 禁止 |
| --- | --- | --- |
| 视图层 `app/views.py`、`templates/` | 渲染、Cookie、表单校验提示 | 不直接连接 Redis/MySQL |
| 实时服务层 `app/services/*realtime*`、`auth_service` | 昵称占位、令牌、热消息、限流、在线与心跳 | 不落库、不做历史分页 |
| 持久服务层 `app/services/history_service.py` | 账号落库、消息归档、审计、历史分页 | 不参与毫秒级限流 |
| 归档机制 `app/services/archiver.py` | Redis 新消息批量、幂等落 MySQL | 不修改热窗口 |
| Redis 热区 | 会话、最近 200 条、在线、限流标记 | 不是唯一数据源 |
| MySQL 冷区 | 历史消息、账号、审计 | 不承担实时判定 |

完整设计（六条数据流、表/key 清单、一致性与恢复）见 [docs/architecture.md](docs/architecture.md)，实训报告见 [docs/report.md](docs/report.md)。

## 目录结构

```
redis-chatroom/
├─ app/
│  ├─ views.py                 # 视图层：只调服务层
│  ├─ config.py                # 业务参数 + 两库连接配置
│  ├─ keys.py                  # Redis key 统一登记
│  ├─ infra/                   # Redis 连接池 / MySQL 连接池
│  └─ services/                # 实时、持久、归档、维护
├─ templates/                  # login.html / chat.html
├─ static/                     # app.css / chat.js（轮询、历史翻页、心跳）
├─ sql/
│  ├─ 01_schema.sql            # 建库 + 三张表 + 索引
│  └─ 02_user.sql              # 应用专用账号 chat_app
├─ scripts/
│  ├─ acceptance_test.py       # F1-F7 验收
│  ├─ concurrency_test.py      # N1 并发正确性（10 线程 x 10 轮）
│  ├─ latency_test.py          # N2 P95（1000 条前后对比）
│  ├─ archive_latency.py       # N3 落库时延
│  ├─ rebuild_redis.py         # N4 重建 + 对账
│  ├─ consistency_check.py     # 三方可重建数据对账
│  ├─ recovery_demo.py         # 清空 Redis 故障演练
│  ├─ degrade_demo.py          # MySQL 不可用降级演练
│  └─ start_redis.ps1 / start_web.ps1
├─ docs/
│  ├─ architecture.md          # 架构与数据架构说明
│  ├─ report.md                # 实训报告
│  └─ evidence/                # 上述脚本生成的 JSON 证据
├─ tools/redis/                # 便携版 Redis 5.0.14（可执行文件不入库）
└─ run.py
```

## 快速开始

### 1. 初始化 MySQL 8.0

```bash
mysql -u root -p < sql/01_schema.sql
mysql -u root -p < sql/02_user.sql
```

`01_schema.sql` 创建 `chatroom` 库与 `accounts`、`messages`、`audit_logs` 三张表；
`02_user.sql` 创建应用账号 `chat_app / ChatApp@123`（仅 DML 权限）。

### 2. 准备 Redis 5.0+

项目使用 Windows 便携版 Redis 5.0.14：
[下载 Redis-x64-5.0.14.1.zip](https://github.com/tporadowski/redis/releases/download/v5.0.14.1/Redis-x64-5.0.14.1.zip)，
解压到 `tools/redis/`（与 `tools/redis/redis.conf` 同级），然后：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start_redis.ps1
```

配置要点：`maxmemory 128mb`、`maxmemory-policy volatile-lru`、`appendonly yes`、仅监听 `127.0.0.1:6379`。

### 3. 安装依赖并启动

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File scripts/start_web.ps1
```

打开 <http://127.0.0.1:5000>，输入昵称即可进入。

连接参数可用环境变量覆盖：`MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_DATABASE`、`REDIS_HOST`、`REDIS_PORT`、`PORT`。

## 功能与验收结果

| 编号 | 需求 | 结果 | 证据 |
| --- | --- | --- | --- |
| F1 | 10 并发同名登录仅 1 成功，账号表 1 行 | PASS | `docs/evidence/acceptance_result.json` |
| F2 | 删除令牌后访问聊天室跳回登录页 | PASS | 同上 |
| F3 | 30 条数据后首屏显示最近 20 条 | PASS | 同上 |
| F4 | 500 字上限；120 秒重复内容拒绝并提示剩余秒数 | PASS（第二次 429，剩余 120 秒） | 同上 |
| F5 | 在线列表进出、登出清理、10 分钟无活动离线 | PASS | 同上 |
| F6 | 每页 20 条游标分页，不重不漏，最早页有提示 | PASS（332 条共 16 页） | 同上 |
| F7 | 300 条后热窗口仍为 200，更早消息走 MySQL | PASS | 同上 |

| 编号 | 指标 | 实测 |
| --- | --- | --- |
| N1 | 并发正确性 | 10 线程 x 10 轮：每轮登录成功 1 次、限流接受 1 条，全部 PASS（`concurrency_result.json`） |
| N2 | 发送接口 P95 < 100ms，不随历史增长 | 空库 P95 **67.5ms**，1000 条后 P95 **47.4ms**（`latency_result.json`） |
| N3 | 发送到 MySQL ≤ 3s | 平均 **111ms**，P95 **136ms**，最大 **140ms**（`archive_latency_result.json`） |
| N4 | 清空 Redis 可重建，差异 0 | 会话失效（302/401），重建 23 个昵称 + 最近 200 条，差异 **0**（`recovery_result.json`） |

其他证据：`consistency_result.json`（1568 条消息、计数器与 MySQL 完全一致）、`degrade_result.json`（MySQL 不可用时登录/发送放行、页面提示、历史 503）。

## 常用脚本

```powershell
# 功能验收（会清理测试数据）
.\.venv\Scripts\python scripts\acceptance_test.py

# 并发正确性（N1）
.\.venv\Scripts\python scripts\concurrency_test.py --rounds 10 --threads 10

# P95 时延（N2，会写入 1000 条）
.\.venv\Scripts\python scripts\latency_test.py

# 落库时延（N3）
.\.venv\Scripts\python scripts\archive_latency.py

# 一致性对账 / 重建 / 故障演练
.\.venv\Scripts\python scripts\consistency_check.py
.\.venv\Scripts\python scripts\rebuild_redis.py
.\.venv\Scripts\python scripts\recovery_demo.py
.\.venv\Scripts\python scripts\degrade_demo.py
```

## 设计说明（摘要）

- **昵称唯一**：登录用一段 Lua 同时完成 `SADD 昵称集合 + SADD 在线集合`，并发下只有一个请求能拿到在线席位；MySQL 的 `uk_nickname` 是最终裁决。
- **昵称规则**：昵称即身份、无密码。在线时同名拒绝；离线后允许原昵称重新登录（账号仍唯一，账号表只有 1 行）。
- **限流**：`SET chat:spam:{昵称}:{内容摘要} 1 NX EX 120` 一条命令完成“判断 + 写入”，失败时 `TTL` 返回剩余秒数。
- **热窗口**：`LPUSH + LTRIM 0 199`，始终只保留 200 条；为空时用 Lua 原子“判空 + 回源 MySQL 最近 200 条”，不灌全量历史。
- **写后异步**：发送只写 Redis 与 pending 队列，归档线程批量落 MySQL，幂等键与 MySQL 唯一索引共用同一值；进程被杀不丢消息（pending/processing + 启动回补）。
- **历史翻查**：按 MySQL 主键游标 `WHERE id < anchor ORDER BY id DESC LIMIT 21`，不经缓存。
- **故障降级**：MySQL 不可用时登录与发送放行、页面展示降级横幅、历史查询明确 503；Redis 被清空后会话失效，用 `rebuild_redis.py` 从 MySQL 重建昵称集合与最近 200 条，对账差异为 0。

更完整的旧数据窗口、丢失窗口量化与“为什么不能只用 Redis”的对比见 [docs/architecture.md](docs/architecture.md)。

## D4 过程证据（需本机补拍）

代码仓库中已包含终端运行输出与 `docs/evidence/*.json`，以下截图需在 Trae 中自行补拍后放入报告：

1. 代码编辑界面 + 内置终端运行 `acceptance_test.py` 的截图；
2. 源代码管理面板中 6 次以上提交记录的截图；
3. GitHub 仓库首页（README 渲染、目录结构）截图；
4. 与 AI 的关键对话记录截图（需求拆解、故障排查）。

GitHub 上传前请先创建公开仓库，然后：

```powershell
& 'C:\Users\xk621\.local\mingit\cmd\git.exe' remote add origin <你的仓库地址>
& 'C:\Users\xk621\.local\mingit\cmd\git.exe' push -u origin main
```
