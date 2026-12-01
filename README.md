# Device Heartbeat Online Migration API

设备心跳周期从**整秒**迁移到**毫秒**的在线迁移服务。旧版配置器（v1，秒）和新版配置器（v2，毫秒）在整个迁移期间同时可读写；迁移按批进行、可查剩余条数、重启后续迁。

技术栈：FastAPI + SQLite（WAL 模式），Docker Compose 一键启动。

---

## 1. 数据模型与迁移思路

旧库（见 `sample/legacy_devices.db`，只按秒存）：

```text
devices(id, name UNIQUE, heartbeat_period INTEGER /* 秒 */, enabled, revision)
```

服务启动时做**只增不改**的在线升级：

```text
devices(..., heartbeat_period INTEGER, heartbeat_period_ms INTEGER NULL, enabled, revision)
migration_state(id CHECK(id=1), last_migrated_id, updated_at)
```

- `heartbeat_period_ms` 为 NULL 表示该行尚未回填，是迁移的唯一判据；
- `migration_state.last_migrated_id` 是高水位检查点，与每批转换在**同一事务**提交，重启后从下一行继续；
- 回填 SQL 只更新 `heartbeat_period_ms`，**不碰 `revision`**——纯单位换算不是配置修改；
- 回填条件带 `heartbeat_period_ms IS NULL`，任何已保存（v1/v2 写入）的周期都不会被覆盖。

两列始终同步维护：v2 写毫秒时，秒列写 `ceil(ms/1000)`；v1 写秒时，毫秒列写 `秒*1000`。因此迁移完成后旧版 API 照常可用。

## 2. 并发与修订号规则

| 规则 | 实现 |
|---|---|
| 两版保存都必须带所见 `revision` | PUT body 必填 `revision`；与库内不一致整笔拒绝，返回 `409`，一行都不改 |
| 回填不得覆盖已保存配置 | 回填只选 `heartbeat_period_ms IS NULL` 的行，UPDATE 同样带该条件 |
| 纯转换不改修订号 | 回填 UPDATE 列表中没有 `revision` |
| 旧版读到向上取整的秒数 | v1 读取统一 `ceil(ms/1000)` |
| 旧版原样回存（秒数没变） | 只更新 `enabled`，保留真实毫秒周期，**不 bump revision** |
| 旧版改了秒数 | 秒→毫秒覆盖真实周期，revision +1 |
| 新版按毫秒读写 | v2 以 `heartbeat_period_ms` 为权威值，revision +1 |
| 迁移期间两版照常读写 | 所有读写与回填互不阻塞（SQLite WAL + 行级条件更新 + 乐观锁） |

## 3. API 一览

### v1 旧版配置器（秒）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/devices` | 列表，周期为向上取整的秒 |
| GET | `/api/v1/devices/{id}` | 单台 |
| POST | `/api/v1/devices` | 新建：`{name, heartbeat_period(秒), enabled}` |
| PUT | `/api/v1/devices/{id}` | 保存：`{revision, heartbeat_period(秒), enabled}`，revision 过期 → 409 |

### v2 新版配置器（毫秒）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v2/devices` | 列表，周期为毫秒（未回填行读取时即时换算，不落库） |
| GET | `/api/v2/devices/{id}` | 单台 |
| POST | `/api/v2/devices` | 新建：`{name, heartbeat_period_ms, enabled}` |
| PUT | `/api/v2/devices/{id}` | 保存：`{revision, heartbeat_period_ms, enabled}`，revision 过期 → 409 |

### 运维迁移接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/migration/status` | 总数、已迁、剩余、高水位、是否完成 |
| GET | `/admin/migration/remaining` | 仅返回 `{remaining_rows, done}`，便于轮询 |
| POST | `/admin/migration/run` | body `{"batch_limit": N}`，本批最多迁 N 条；省略时用 `DEFAULT_BATCH_LIMIT`；超过 `MAX_BATCH_LIMIT` 返回 422 |

另：`GET /health` 健康检查；`GET /docs` Swagger UI。

## 4. Docker Compose 启动

```bash
docker compose up --build
# 首次启动自动把镜像内的旧库样例复制到命名卷 device_data，再执行在线升级
```

服务监听 `http://localhost:8000`。重启容器会复用卷中的库，回填从检查点继续；想从头演示可执行 `docker compose down -v` 后再 up。

可用环境变量：`DB_PATH`、`DEFAULT_BATCH_LIMIT`（默认 3，便于观察分批）、`MAX_BATCH_LIMIT`（默认 10000）。

## 5. API 演示

容器（或本地服务）启动后：

```bash
./scripts/demo.sh                      # 默认 http://localhost:8000
BASE_URL=http://127.0.0.1:8000 ./scripts/demo.sh
```

演示覆盖：两版读取 → 分批回填与剩余条数 → v2 毫秒编辑与 409 冲突 → v1 原样回存只改启停 → v1 改秒覆盖周期 → 完成回填且已保存值不被覆盖。

## 6. 本地开发与自测

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

python scripts/create_sample_db.py sample/legacy_devices.db   # 重新生成旧库样例
python -m pytest -q                                          # 21 个自测用例

# 本地起服务（不依赖 Docker）
DB_PATH=/tmp/devices.db python -m uvicorn app.main:app --reload
```

## 7. 目录结构

```text
app/
  config.py              # 环境变量配置
  database.py            # 连接、在线 DDL、两版读写、乐观锁、分批回填
  schemas.py             # 请求/响应模型与校验
  routers/
    devices_v1.py        # 旧版 API（秒，向上取整）
    devices_v2.py        # 新版 API（毫秒）
    migration.py         # 运维迁移接口
  main.py                # 应用工厂，启动时幂等升级库结构
sample/legacy_devices.db # 只按秒存的旧库样例（10 台设备，无 ms 列）
scripts/create_sample_db.py
scripts/demo.sh
tests/                   # pytest：迁移机制 / v1 / v2 / 并发冲突，共 21 例
docker/entrypoint.sh     # 首次启动播种旧库样例，之后复用现有库
Dockerfile, docker-compose.yml
```

## 8. 交付说明

**已实现**：上述全部接口与规则；在线只增式 DDL；分批回填 + 检查点续迁 + 剩余条数查询；两版乐观锁（409 整笔拒绝）；v1 向上取整读取、原样回存只改启停、改秒才覆盖周期；回填不覆盖已存值且不改 revision；WAL 并发；Compose 与演示脚本；旧库样例。

**已验证**：`pytest` 21/21 通过（含正常路径、冲突路径、回填不覆盖、转换不改 revision、重启续迁、并发读写）；本地真实 uvicorn 进程跑通 `demo.sh` 全流程；手动模拟半迁移状态后重启，确认从检查点 id=4 续迁；校验了 shell 与 compose 语法。

**未完成/未验证**：当前环境没有 Docker 守护进程，`docker compose build/up` 未实际构建运行（Dockerfile/compose 已编写并通过 YAML 与脚本语法检查，依赖版本与本地验证一致）；未做鉴权，运维接口默认仅限内网暴露；没有自动定时回填，需要由运维或外部调度周期调用 `/admin/migration/run`。
