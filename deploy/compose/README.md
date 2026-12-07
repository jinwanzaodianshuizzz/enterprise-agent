# 本地开发基础设施栈（Docker Compose）

本目录提供 Enterprise Agent V2.0 的**本地开发基础设施**：PostgreSQL、Redis、RabbitMQ、MinIO、Milvus（连同其必需的 etcd 与对象存储依赖）。

只负责基础设施，**不含任何应用进程**（API / Worker 镜像属 Phase 1 之后，见基线 §17.1）。

## 文件

| 文件 | 作用 | 入库 |
|---|---|---|
| `compose.yaml` | 开发栈编排（项目名 `enterprise-agent-dev`） | ✅ |
| `.env.example` | 环境变量模板（示例口令） | ✅ |
| `.env` | **本地真实环境变量**（含真实口令） | ❌ 已被 `.gitignore` 忽略 |
| `compose.test.yaml` | 测试专用 PostgreSQL + Redis 实例（项目名独立，端口 15432 / 16379，数据在 tmpfs） | ✅ |

首次使用：

```bash
cp deploy/compose/.env.example deploy/compose/.env
# 编辑 .env，填上所有**留空的口令项**（示例：openssl rand -hex 16）
```

口令类变量在模板里**留空**（而不是写占位文本）：compose 对它们用 `${VAR:?...}` 判定，留空即视为「未配置」并直接报错退出。刻意不用占位文本 —— 占位文本会被当成「已设置」，忘记替换就会以弱口令拉起一个能连上的服务。

## 常用命令

所有命令在仓库根目录执行（`-f` 指向本目录的 compose 文件）。

```bash
# 启动全部基础设施（后台）
docker compose -f deploy/compose/compose.yaml up -d

# 停止（保留数据卷）
docker compose -f deploy/compose/compose.yaml down

# 查看容器状态（含健康状态）
docker compose -f deploy/compose/compose.yaml ps

# 查看某个服务的日志
docker compose -f deploy/compose/compose.yaml logs -f milvus

# 重启某个服务
docker compose -f deploy/compose/compose.yaml restart redis

# 检查健康状态（只看健康检查结果）
docker compose -f deploy/compose/compose.yaml ps --format 'table {{.Service}}\t{{.Status}}'

# 校验 compose 配置（不启动）
docker compose -f deploy/compose/compose.yaml config --quiet
```

> ⚠ **不要给 `down` 加 `-v`**。`-v` 会删除命名卷 —— PostgreSQL 数据、Milvus 向量与索引、MinIO 文档原件将不可恢复。开发期要重置数据库结构，用 `scripts/dev_reset_db.sql`（只 DROP 五个 Schema，不动卷）。

## 服务与端口

| 服务 | 容器内端口 | 宿主机端口（默认） | 用途 |
|---|---|---|---|
| `postgres` | 5432 | 127.0.0.1:5432 | Runtime 状态事实来源 |
| `redis` | 6379 | 127.0.0.1:6379 | 缓存 / Pub/Sub / 限流 |
| `rabbitmq` | 5672 | 127.0.0.1:5672 | AMQP 接入 |
| `rabbitmq` | 15672 | 127.0.0.1:15672 | 管理台（浏览器） |
| `minio` | 9000 | 127.0.0.1:9000 | S3 API（应用侧对象存储） |
| `minio` | 9001 | 127.0.0.1:9001 | MinIO Web 控制台 |
| `milvus` | 19530 | 127.0.0.1:19530 | Milvus gRPC |
| `milvus` | 9091 | 127.0.0.1:9091 | Milvus 健康检查 / 指标 |
| `milvus-etcd` | 2379 | **不暴露** | Milvus 元数据 |
| `milvus-minio` | 9000 | **不暴露** | Milvus 专属对象存储 |

所有对外端口都显式绑定 `127.0.0.1`，不向局域网/公网暴露。端口可在 `.env` 中调整（`*_HOST_PORT` 变量）。

### 地址区分

- **宿主机访问**（本地 `uvicorn`、脚本、`psql`）：`127.0.0.1:<宿主机端口>`
- **容器内访问**（容器之间）：`服务名:容器内端口`，例如 `postgres:5432`、`milvus:19530`
- 容器内**不要**写 `127.0.0.1` —— 那指向容器自己，不是别的服务。

示例（应用在宿主机运行时）：

```bash
psql "postgresql://enterprise_agent:<口令>@127.0.0.1:5432/enterprise_agent"
```

## 容器健康检查约定

**容器健康 ≠ 应用就绪** —— 这是两件事，判据不同，处置也不同。

| | 容器 healthcheck | 应用 readiness（`/health/ready`） |
|---|---|---|
| 问的问题 | 这个**容器进程**还活着吗 | 这个**应用**现在能接业务流量吗 |
| 判定依据 | 容器内的一条本地命令 | 进程阶段 + 关键依赖的连通性探测 |
| 失败后果 | 编排系统**重启**容器 | 编排系统**摘流量**（**不重启**） |
| 涉及依赖 | 只看容器自身 | 看关键依赖（PostgreSQL 等） |

**本栈的服务**（PostgreSQL / Redis / RabbitMQ / MinIO / Milvus / etcd）都是
**基础设施容器**，它们各自的 healthcheck 判的是「**这个服务自己**是否可用」，
与应用的 readiness 无关。

**应用容器将来落地时的约定**（Phase 1 之后）：

- 应用容器的 healthcheck **只用 liveness**（`GET /health/live`）——
  恒 200、零外部依赖判定。**绝不用 readiness 做容器健康检查**：
  数据库宕机时 readiness 会变 503，若据此判定容器不健康，编排系统会反复重启
  应用 —— 而重启也连不上数据库，只会把「摘流量」变成「无限重启」。
- **readiness 失败不触发容器重启**，只用于摘流量。
- `depends_on` 一律用 `condition: service_healthy`（而不是裸列表）：
  裸列表只保证「启动顺序」，不保证「**已就绪**」。
- 每个 healthcheck 必须写全 `test` / `interval` / `timeout` / `retries` /
  **`start_period`** —— `start_period` 给出启动窗口内的失败豁免，
  没有它，编排会在启动窗口内误判。
- 编排配置**一律用规范路径** `/health/live`、`/health/ready`；
  `/healthz`、`/readyz` 是 ADR-0021 D1 保留的**弃用别名**，仅供既有配置兼容。

上述约定由 `backend/tests/unit/test_compose_healthchecks.py` 静态守护
（解析 `compose.yaml` 与 `compose.test.yaml`，断言每个服务都定义了 healthcheck
且字段齐全、`depends_on` 使用 `service_healthy`）。

## 数据库初始化

`scripts/` 已**只读**挂载到 postgres 容器的 `/scripts`：

```
../../scripts → /scripts:ro
```

**唯一推荐入口 —— 用容器内自带的 psql：**

```bash
docker compose -f deploy/compose/compose.yaml exec -T postgres \
  psql -U enterprise_agent -d enterprise_agent -f /scripts/init_db.sql
```

为什么不用宿主机 psql：

1. **psql 专有元命令** —— `init_db.sql` 依赖 `\set` / `\ir` / `\echo`。
   `\ir` 引入的版本化脚本若由非 psql 执行器运行，会被**静默跳过**（不报错，但表根本没建）—— 这是最危险的失败模式。
2. **版本同源** —— 容器内 psql 与 PG16 服务端同镜像、版本永远一致。宿主机 psql 版本不确定（本机是 Homebrew 的 PG12 psql），与服务端不同源。

> 实测澄清：宿主机 PG12 的 psql **确实能**连 PG16 服务端并正常执行本脚本（`num_nonnulls` 是服务端内置函数，与客户端版本无关）。但「能跑通」不等于「应当依赖」—— 换一台机器、换一个 psql 版本就可能出问题，且容器入口零额外依赖。

开发期重置数据库结构（**只 DROP 五个 Schema，不动卷**）同样走容器入口：

```bash
docker compose -f deploy/compose/compose.yaml exec -T postgres \
  psql -U enterprise_agent -d enterprise_agent -f /scripts/dev_reset_db.sql
```

`init_db.sql` 是**幂等**的，可重复执行；已存在的对象会输出 `NOTICE ... already exists, skipping` 并跳过。

## 数据卷

全部使用 Docker 命名卷，**不使用容器临时文件系统**保存重要数据，也不配置任何自动清理策略。

| 卷 | 容器路径 | 内容 | 可否删除 |
|---|---|---|---|
| `ea-postgres-data` | `/var/lib/postgresql/data` | 业务数据库全部数据 | ❌ |
| `ea-redis-data` | `/data` | AOF 持久化文件 | ⚠ 可（Redis 非事实来源） |
| `ea-rabbitmq-data` | `/var/lib/rabbitmq` | 队列、用户、权限 | ❌ |
| `ea-minio-data` | `/data` | 知识库文档原件 | ❌ |
| `ea-milvus-data` | `/var/lib/milvus` | Milvus 本地数据 | ❌ |
| `ea-milvus-etcd` | `/etcd` | Milvus collection 元数据 | ❌ |
| `ea-milvus-minio` | `/minio_data` | Milvus segment / index 对象 | ❌ |

## 镜像与 Apple Silicon（ARM64）兼容性

本机为 Apple Silicon（arm64）。所选镜像**全部提供官方 ARM64 变体**，无需 `platform: linux/amd64` 模拟（模拟会带来显著性能损失）：

下表的 ARM64 一列是**在本机实测**的结果（`docker image inspect` 读到的镜像架构），不是从官方文档抄来的声明。

| 镜像 | 本机实测架构 | 说明 |
|---|---|---|
| `postgres:16-alpine` | `linux/arm64` | 官方多架构 |
| `redis:7-alpine` | `linux/arm64` | 官方多架构 |
| `rabbitmq:3.13-management-alpine` | `linux/arm64` | 官方多架构 |
| `milvusdb/minio:RELEASE.2024-12-18T13-15-44Z` | `linux/arm64` | 官方多架构（应用侧 + Milvus 侧各一份） |
| `quay.io/coreos/etcd:v3.5.25` | `linux/arm64` | 官方多架构 |
| `milvusdb/milvus:v2.5.6` | `linux/arm64` | 官方多架构（Milvus 自 v2.4 起提供 arm64） |

**全部镜像均原生支持 ARM64，无需 `platform: linux/amd64` 模拟**（模拟会带来显著性能损失）。

复验命令：

```bash
docker image inspect \
  postgres:16-alpine redis:7-alpine rabbitmq:3.13-management-alpine \
  milvusdb/minio:RELEASE.2024-12-18T13-15-44Z \
  quay.io/coreos/etcd:v3.5.25 milvusdb/milvus:v2.5.6 \
  --format '{{.RepoTags}} => {{.Architecture}}'
```

若将来引入某个仅有 amd64 的镜像，在 compose 中写 `platform: linux/amd64` 并在此表登记 —— 不允许为了「能起来」而悄悄换成别的版本。

### 关于应用侧 MinIO 的镜像选择

应用侧 MinIO 默认用 `milvusdb/minio:RELEASE.2024-12-18T13-15-44Z`（MinIO 官方源码的构建版，支持 `--console-address` 内嵌 Web 控制台，S3 API 与官方一致）。

原因：**本机网络环境下**拉取官方 `minio/minio` 镜像会被 Docker Hub 拒绝（HTTP 401 `insufficient_scope`，登录后仍失败；同一 IP 可正常拉取 alpine / rabbitmq / milvusdb / milvus），属于该仓库/IP 的上游限制，**不是本项目配置问题**，也不是 MinIO 官方镜像「普遍需要认证」。换镜像的唯一目的是让本地环境能起来，不涉及版本能力差异。

若你的环境能正常访问 Docker Hub，把 `.env` 里的一行改回官方镜像即可，**不需要改 compose 文件**：

```bash
MINIO_IMAGE=minio/minio:RELEASE.2024-12-18T13-15-44Z
```

应用侧 MinIO 与 Milvus 自带的 `milvus-minio` 始终是两个**独立容器 + 独立卷**，无论用哪个镜像，命名空间与生命周期都不互相干扰。

## 与测试栈的关系

`compose.test.yaml` 是**另一套完全独立的栈**，与本栈互不共享网络、卷或数据库：

| | 开发栈 | 测试栈 |
|---|---|---|
| 文件 | `compose.yaml` | `compose.test.yaml` |
| 项目名 | `enterprise-agent-dev` | `enterprise-agent-test` |
| PostgreSQL 端口 | 5432 | 15432 |
| Redis 端口 | 6379 | 16379 |
| RabbitMQ 端口（AMQP） | 5672 | 15673 |
| 数据 | 命名卷，持久 | tmpfs，容器销毁即消失 |
| 用途 | 本地开发 | 集成测试（每次跑新建临时库 / 逐用例 key 前缀） |

两者项目名不同，因此 `docker compose ... down` 不会误删对方的容器与卷。

> **一次性提示**：测试栈的项目名从默认（`compose`）改为 `enterprise-agent-test` 后，若本机还留着旧项目创建的 `ea_test_pg` 容器，新项目会因容器名冲突而无法创建。执行一次 `docker rm ea_test_pg`（该容器数据在 tmpfs，删除不丢数据）后即可正常使用。
>
> 后续已改为**不写 `container_name`**，容器名随项目名走（`enterprise-agent-test-postgres-test-1`），不会再出现跨项目名冲突。

集成测试仍按 `backend/tests/settings.py` 的约定连接 15432 的测试实例，不受本栈影响。
Redis 测试实例的地址与一次性口令同样只在 `backend/tests/settings.py` 中声明
（`TEST_REDIS_URL`），测试只认 `EA_TEST_*` 前缀。

## 应用侧变量样例（编排变量 → `EA_*`）

应用进程（`backend/`）**只认 `EA_*` 前缀的环境变量**，且**不读 `.env` 文件**
（ADR-0020 D6）。因此本地开发的做法是：把下面两套样例之一**由 shell 加载**，
再启动应用 —— 本地与 Docker 部署**用同一套变量名**，差别只在值的来源。

| 编排变量 | 应用侧变量 | 取值来源 |
|---|---|---|
| `POSTGRES_USER` | `EA_DATABASE_URL` | 用户名 |
| `POSTGRES_PASSWORD` | `EA_DATABASE_URL` | 口令 |
| `POSTGRES_DB` | `EA_DATABASE_URL` | 库名 |
| `POSTGRES_HOST_PORT` | `EA_DATABASE_URL` | 端口 |
| （固定） | `EA_DATABASE_URL` | 协议 `postgresql://` |
| `REDIS_PASSWORD` | `EA_REDIS_URL` | 口令 |
| `REDIS_HOST_PORT` | `EA_REDIS_URL` | 端口 |
| （固定） | `EA_REDIS_URL` | 协议 `redis://` |

RabbitMQ / MinIO / Milvus **目前没有对应的应用侧配置项** —— 它们的配置面随
各自客户端模块一起落地。

### 开发栈样例（`compose.yaml`，端口 5432 / 6379）

```bash
# 口径：把 deploy/compose/.env 里的实际值代进来；口令含 @ / : / / 等字符时
# 必须做 URL 百分号编码。
export EA_ENVIRONMENT=development
export EA_DATABASE_URL='postgresql://enterprise_agent:CHANGE_ME@127.0.0.1:5432/enterprise_agent'
export EA_REDIS_URL='redis://:CHANGE_ME@127.0.0.1:6379/0'
export EA_LOG_LEVEL=INFO
export EA_CORS_ORIGINS='http://localhost:5173'
```

### 测试栈样例（`compose.test.yaml`，端口 15432 / 16379 / 15673）

测试栈是**另一套完全独立的栈**（tmpfs、一次性口令、端口不同）。手工连测试栈时
用这一套 —— 注意端口是 **15432 / 16379 / 15673**，不是开发栈的
5432 / 6379 / 5672：

```bash
export EA_ENVIRONMENT=testing
export EA_DATABASE_URL='postgresql://ea_test:testpass@127.0.0.1:15432/postgres'
export EA_REDIS_URL='redis://:redis-test-only-pw@127.0.0.1:16379/0'
export EA_RABBITMQ_URL='amqp://ea_test:test-only-pw@127.0.0.1:15673/'
```

> `testing` 环境的连接目标**默认只允许本机**（`127.0.0.1` / `localhost` / `::1`）——
> 上面两套样例都是本机地址，无需额外开关。若确需连别处，显式设置
> `EA_ALLOW_REMOTE_HOSTS=<host1,host2>` 放行（默认禁止，例外需显式声明）。

> 样例中的口令是**占位值 / 测试栈的一次性口令**，不是任何环境的真实凭据。
> 真实口令只写在被 `.gitignore` 忽略的 `deploy/compose/.env` 与本地 `backend/.env` 里。

## 验证结论（本机实测，Apple Silicon / Docker Desktop）

已验证：

- `docker compose config --quiet` 对 `compose.yaml` 与 `compose.test.yaml` 均通过。
- 7 个服务全部 `healthy`：milvus / milvus-etcd / milvus-minio / minio / postgres / rabbitmq / redis。
- 6 个镜像的实测架构均为 `linux/arm64`（见上文 ARM64 表与复验命令）。
- 命名卷持久化有效：重启 `minio` 后其卷内对象仍在。
- `docker compose down`（不带 `-v`）后再 `up -d`，容器重建、数据卷保留。
- 测试栈独立：项目名 `enterprise-agent-test`，PostgreSQL 监听 127.0.0.1:15432，与开发栈 5432 互不干扰；`backend/tests/integration/database` 测试集通过。
- 测试栈 Redis 独立：`redis-test` 监听 127.0.0.1:16379（与开发栈 6379 互不干扰），数据在 tmpfs；`backend/tests/integration/redis` 测试集（14 项）对真实实例通过。
- 测试栈 RabbitMQ 独立：`rabbitmq-test` 监听 127.0.0.1:15673（与开发栈 5672 互不干扰），数据目录在 tmpfs；`backend/tests/integration/rabbitmq` 测试集对真实 Broker 通过。
- `deploy/compose/.env` 被 `.gitignore` 命中（`git check-ignore -v deploy/compose/.env`），仓库内不含真实口令。

**未验证 / 需注意**：

- 官方 `minio/minio` 镜像在本机拉不下来（HTTP 401），因此**该镜像的 ARM64 变体未实测**；应用侧 MinIO 实际跑在 `milvusdb/minio` 上。若改回官方镜像，请自行复验其架构与启动。
- 5 个 Schema 与 42 张表由 `scripts/init_db.sql` 创建（**只建空表结构，不含种子数据**）。执行入口见上文「数据库初始化」。
- 各服务对外协议的深度功能（S3 上传、AMQP 收发、Milvus collection 读写）未在 0.3B 做功能验证 —— 已在 Phase 0.3C 验收阶段全部实测通过。
