# Phase 1.3 · 最小聊天前端（6 项）

**阶段定位**：基线 Phase 1（工程基础与核心 Agent）的第 **4** 个实施子阶段，
也是**基线 Phase 1 的最后一个子阶段**。

Phase 1.0 交付了「同步执行一次 Agent 交互」，Phase 1.1 交付了「登录与令牌」，
Phase 1.2 交付了「会话与消息的持久化」——
本阶段把三者**接成一条用户能亲手走通的链路**：
登录 → 建会话 → 列会话 → 发消息 → 看回复。

**边界**（ADR-0027 D2 —— 功能范围从 8 项**收敛为 6 项**）：

| # | 项 | 归属 |
|---|---|---|
| 1 | 登录 | ✅ 本阶段 |
| 2 | 会话列表 | ✅ 本阶段 |
| 3 | 新建会话 | ✅ 本阶段 |
| 4 | 消息发送 | ✅ 本阶段（**同步请求-响应**） |
| 5 | Markdown 消息渲染 | ✅ 本阶段 |
| 6 | 基础错误展示 | ✅ 本阶段 |
| — | SSE 流式接收 | ❌ **Phase 2 切片 C** |
| — | 生成中断 | ❌ **Phase 2 切片 C** |

**依赖**：Phase 1.1（令牌）、Phase 1.2（四个会话端点）。

**技术选型与状态边界** —— 全部由
[ADR-0040](../adr/0040-phase-1.3-minimal-chat-frontend-stack-and-state.md)
裁决（D1 ~ D8）。本规格只描述**实现形态**。

---

## 一、模块落点

| 模块 | 路径 | 职责 |
|---|---|---|
| HTTP 封装 | `src/api/client.ts` | 拼 URL、注入令牌、解析错误信封、网络故障文案 |
| 认证接口 | `src/api/auth.ts` | `POST /api/v1/auth/login` |
| 会话接口 | `src/api/sessions.ts` | 四个会话端点的调用与**响应形状的窄化** |
| 类型 | `src/api/types.ts` | 请求 / 响应类型 |
| 认证态 | `src/composables/useAuth.ts` | 令牌存取、过期判定、登录 / 登出 |
| 路由 | `src/router/index.ts` | 两条路由 + 认证守卫 |
| 登录页 | `src/views/LoginView.vue` | 登录表单 |
| 聊天页 | `src/views/ChatView.vue` | 会话列表 + 消息区 + 错误展示 |
| 会话侧栏 | `src/components/SessionSidebar.vue` | 会话列表、新建、退出登录 |
| 消息区 | `src/components/MessageThread.vue` | 消息列表 + 输入框 + 发送 |
| 消息气泡 | `src/components/MessageBubble.vue` | 单条消息的 Markdown 渲染 |
| 标题派生 | `src/utils/session-title.ts` | 首条用户消息 → 标题（D6） |

**为什么后端不需要改** —— Phase 1.2 的四个端点已经够用：
标题由前端派生（D6）、消息列表回源重拉（D7），
**不需要新增任何后端字段或端点**。

---

## 二、HTTP 封装（ADR-0040 D2）

### 2.1 统一入口

```ts
request<T>(path: string, options?: { method?, body?, token? }): Promise<T>
```

**行为**：

| 情形 | 行为 |
|---|---|
| 2xx | 返回解析后的 JSON |
| 非 2xx | 抛 `ApiError`（带 `code` / `category` / `message` / `requestId` / `status`） |
| 信封**解析不出** | 抛 `ApiError`（`code = "HTTP_ERROR"`，`message` 用状态码兜底） |
| 网络故障（连不上） | 抛 `ApiError`（`code = "NETWORK_ERROR"`，**面向用户**的文案） |

**URL 前缀** —— `/api/v1` 写死在封装里（与后端 `EA_API_PREFIX` 默认值一致）。
**为什么写死**：前缀是**部署形态**的事，但前端是**同源**部署（走 Vite 代理），
前缀由后端决定、后端也配置在 `EA_API_PREFIX`。
**这里接受「前端默认 `/api/v1`」** —— 若后端改了前缀，
前端需要同步改一行常量（**记为待办**，Phase 2 生产化时统一改为构建期注入）。

### 2.2 错误信封解析（`docs/api/http-error-envelope.md`）

后端错误统一形如：

```json
{ "error": { "code": "...", "category": "...", "message": "...", "request_id": "..." } }
```

**解析规则**：`code` / `category` / `message` / `request_id` **逐字取用**；
缺字段时**逐个回退**（不整包丢弃 —— 一个缺 `category` 的错误仍值得显示）。

**展示规则**（组件层）：显示 `message`（面向用户），
并以**次要样式**显示 `code` 与 `request_id` —— 后者用于**对账服务端日志**。

---

## 三、认证态（ADR-0040 D4 / D5）

### 3.1 存储

| 项 | 值 |
|---|---|
| 存储介质 | `sessionStorage` |
| 键 | `ea.auth.session` |
| 内容 | `{accessToken, expiresIn, savedAt, userId, tenantId, displayName, roles}` |

**过期判定** —— `savedAt + expiresIn × 1000 ≤ Date.now()` ⇒ 未认证。

### 3.2 恢复时机

**应用启动、首次路由导航之前**必须完成恢复 ——
否则刷新页面会被守卫判成「未登录」而弹回登录页。

### 3.3 登出

清 `sessionStorage` + 清模块级状态 + 跳 `/login`。
**不做「服务端令牌吊销」** —— 后端令牌是**无状态 JWT**，
吊销需要额外的黑名单机制（属 Phase 6 管理端范围）。

---

## 四、界面行为

### 4.1 登录页

| 字段 | 必填 | 说明 |
|---|---|---|
| 租户编码 `tenant_code` | ✅ | **必填** —— 用户名只在租户内唯一（后端契约） |
| 用户名 `username` | ✅ | |
| 口令 `password` | ✅ | |

**失败**：统一错误信封的 `message` 以 `el-alert` 展示；
**不区分「用户不存在」与「口令错」** —— 后端已统一文案，前端不二次加工。

### 4.2 聊天页

**左栏（会话侧栏）**：

* 顶部：当前用户（`display_name`）+ **新建会话**按钮 + **退出登录**按钮；
* 主体：会话列表，按 `updated_at` 倒序（后端已排序，前端不重排）；
* 每项：标题（派生，见 §五）+ 更新时间。

**右栏（消息区）**：

* 顶部：当前会话标题；
* 主体：消息列表（**user 右对齐 / assistant 左对齐**），空会话显示占位；
* 底部：多行输入框 + 发送按钮；**发送中禁用输入与按钮**。

### 4.3 六项功能的落点

| 功能 | 落点 |
|---|---|
| 登录 | `LoginView.vue` → `useAuth().login()` → 跳 `/chat` |
| 会话列表 | `ChatView.vue` 挂载时 `GET /sessions` |
| 新建会话 | `SessionSidebar.vue` → `POST /sessions` → 刷新列表并选中 |
| 消息发送 | `MessageThread.vue` → `POST /sessions/{id}/messages` → **回源重拉历史**（D7） |
| Markdown 渲染 | `MessageBubble.vue` → `markdown-it`（`html: false`，D3） |
| 基础错误展示 | 所有请求的错误 → 页面顶部 `el-alert`（`message` + `code` + `request_id`） |

---

## 五、会话标题派生（ADR-0040 D6）

**规则**：取该会话**第一条 `role == "user"`** 的消息内容 → 去掉换行 →
截断到 **40** 字符 → 为空则「**新会话**」。

**时机**：**懒派生** —— 未打开过的会话显示「新会话」；
打开后（消息历史回源）派生并**就地更新**列表项。
**不为列表每一项发请求**。

---

## 六、测试（ADR-0040 D8）

**基建**：`vitest@5.1.2` + `jsdom@31.0.1`（devDependencies）+ `vitest.config.ts`。

**测什么**（三处纯逻辑）：

| 被测 | 断言要点 |
|---|---|
| `parseErrorEnvelope` | 信封**逐字取用**；缺字段**逐个回退**；非信封载荷 ⇒ `HTTP_ERROR` |
| `useAuth` | 存取往返；**过期判定**（`savedAt + expiresIn`）；登出清空 |
| `deriveSessionTitle` | 取**首条 user** 消息；截断 40 字符；无用户消息 ⇒ 「新会话」 |

**不测组件** —— 组件几乎只有 Element Plus 编排，无值得快照的业务逻辑；
引入 `@vue/test-utils` 的投入产出比不划算。

**手工验收**（无自动化覆盖的部分）：浏览器里跑通
「登录 → 新建会话 → 发消息 → 看 Markdown 回复」。

---

## 七、验收标准

| # | 标准 | 验证方式 |
|---|---|---|
| 1 | `npm run build` 与 `npm run type-check` 通过 | 命令 |
| 2 | `npm test` 全绿 | 命令 |
| 3 | 登录成功后**刷新页面仍处于已登录态** | 手工 |
| 4 | 未登录访问 `/chat` 被重定向到 `/login` | 手工 |
| 5 | 新建会话后列表出现该会话并自动选中 | 手工 |
| 6 | 发消息后**用户消息与助手回复都出现在消息区** | 手工 |
| 7 | 助手回复里的 **Markdown（标题 / 列表 / 代码块）被渲染** | 手工 |
| 8 | 消息里的 `<script>` **不被执行**（`html: false`） | 手工 + 单元 |
| 9 | 后端不可用时**页面显示可读的错误文案**，不白屏 | 手工 |
| 10 | 错误提示里带 `code` 与 `request_id`，可用于对账日志 | 手工 |
| 11 | **不引入** `axios` / `pinia`（`package.json` 可查） | 命令 |
| 12 | 依赖版本**精确锁定**（无 `^` / `~`） | 命令 |

---

## 八、不在本阶段范围

* **SSE 流式接收** / **生成中断** —— Phase 2 切片 C；
* **会话重命名 / 删除** —— 无后端端点；
* **多会话并行** —— 后端有约束（同一 Session 一次一个活动 Run），
  但本阶段是**同步**执行，前端自然一次只发一条；
* **审批 UI** —— CLAUDE.md §5.5 明确 Phase 1 不开发；
* **管理后台** —— Phase 6。
