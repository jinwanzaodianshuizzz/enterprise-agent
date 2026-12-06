# Phase 1.3 · 最小聊天前端 —— 票据

**阶段**：Phase 1.3 · 最小聊天前端（6 项）
**规格**：[`phase-1.3-minimal-chat-frontend.md`](./phase-1.3-minimal-chat-frontend.md)
**裁决**：[ADR-0040](../adr/0040-phase-1.3-minimal-chat-frontend-stack-and-state.md)（D1 ~ D8）
**票据编号**：`EA-1130-T01 ~ T08`

> 与 Phase 2 切片 B 同制：**票据只在本文档内**，不另开 GitHub Issue。

---

## EA-1130-T01 · 依赖引入与测试基建

**目标**：引入 4 个依赖并把前端测试跑起来。

**内容**

1. `npm install vue-router@4.6.5 markdown-it@15.0.3`（dependencies）；
2. `npm install -D vitest@5.1.2 jsdom@31.0.1`（devDependencies）；
3. 新增 `vitest.config.ts`（`environment: 'jsdom'`、`include: ['src/**/*.test.ts']`）；
4. `package.json` 增加 `"test": "vitest run"` 脚本。

**验收**

* `npm ls --depth=0` 列出 4 个新包，版本**精确**（无 `^` / `~`）；
* `npx vitest run` 能跑（哪怕只有一个空测试文件）。

**注意** —— `markdown-it@15` **自带类型声明**，**不要**再装 `@types/markdown-it`。

---

## EA-1130-T02 · HTTP 封装与错误信封解析

**目标**：`src/api/client.ts` —— 一个薄封装（ADR-0040 D2）。

**内容**

1. `ApiError` 类（`code` / `category` / `message` / `requestId` / `status`）；
2. `parseErrorEnvelope(payload: unknown, status: number): ApiError` ——
   **纯函数**，逐字取用 `code` / `category` / `message` / `request_id`，
   **缺字段逐个回退**；
3. `request<T>()` —— 拼 `/api/v1` 前缀、注入 `Authorization: Bearer`、
   非 2xx 抛 `ApiError`、网络故障抛**面向用户**的文案。

**验收**

* 单元测试覆盖：正常信封、缺字段信封、非信封载荷、网络故障；
* 不引入 `axios`。

---

## EA-1130-T03 · 认证态与会话接口

**目标**：`src/api/types.ts` / `src/api/auth.ts` / `src/api/sessions.ts` /
`src/composables/useAuth.ts`。

**内容**

1. 类型：登录结果、会话摘要、消息项、发消息结果；
2. `login()` / `listSessions()` / `createSession()` / `listMessages()` /
   `sendMessage()` 五个调用；
3. `useAuth()`：模块级 `ref` + `sessionStorage` 存取 +
   **过期判定**（`savedAt + expiresIn × 1000 ≤ Date.now()`）+ 登出；
4. `restore()` —— 启动时恢复，**首次路由导航前完成**。

**验收**

* 单元测试：存取往返、过期判定、登出清空；
* 令牌**只**落 `sessionStorage`（键 `ea.auth.session`），**不落 `localStorage`**。

---

## EA-1130-T04 · 路由与守卫

**目标**：`src/router/index.ts`（ADR-0040 D1）。

**内容**

1. `/login` → `LoginView.vue`；`/chat` → `ChatView.vue`；
   `/` 与其它路径 → 重定向 `/chat`；
2. 守卫：未认证访问 `/chat` ⇒ `/login`；已认证访问 `/login` ⇒ `/chat`；
3. `main.ts`：**先恢复认证态，再挂载路由**。

**验收**

* 刷新 `/chat` 不被弹回 `/login`（令牌有效时）；
* 未登录访问 `/chat` 被弹回 `/login`。

---

## EA-1130-T05 · 登录页

**目标**：`src/views/LoginView.vue`。

**内容**

1. `el-form` 三字段：`tenant_code`（**必填**）/ `username` / `password`；
2. 提交 → `useAuth().login()` → 成功跳 `/chat`；
3. 失败 → `el-alert` 展示信封 `message`。

**验收**

* 空字段不提交；
* 口令错误时**显示后端给的文案**（不二次加工成「用户不存在」）。

---

## EA-1130-T06 · 会话侧栏与聊天页

**目标**：`src/views/ChatView.vue` / `src/components/SessionSidebar.vue`。

**内容**

1. 聊天页挂载时拉会话列表（`limit` 取默认 50）；
2. 侧栏：当前用户、**新建会话**、**退出登录**、会话列表；
3. 新建会话 ⇒ `POST /sessions` ⇒ 刷新列表并**选中**新会话；
4. 选中会话 ⇒ 拉消息历史 ⇒ **懒派生标题**（§五）并就地更新列表项。

**验收**

* 新建会话后列表出现该会话并自动选中；
* 列表项未打开过时显示「新会话」，打开后显示派生标题。

---

## EA-1130-T07 · 消息区与 Markdown 渲染

**目标**：`src/components/MessageThread.vue` /
`src/components/MessageBubble.vue` / `src/utils/session-title.ts`。

**内容**

1. 消息列表（user 右对齐 / assistant 左对齐）、空会话占位；
2. 多行输入 + 发送按钮；**发送中禁用**；
3. 发送 ⇒ `POST /sessions/{id}/messages` ⇒ **回源重拉历史**（ADR-0040 D7）；
4. `markdown-it` 渲染（`html: false` / `linkify: true` / `breaks: true`）；
5. `deriveSessionTitle()`：首条 user 消息 → 去换行 → 截断 40 字符；
   无用户消息 ⇒ 「新会话」。

**验收**

* 单元测试覆盖 `deriveSessionTitle` 的三条规则；
* 消息里的 `<script>` **不被执行**；
* 助手回复的 Markdown（标题 / 列表 / 代码块）**被渲染**。

---

## EA-1130-T08 · 错误展示与文档回填

**目标**：把错误呈现到位，并把口径同步到文档。

**内容**

1. 页面顶部 `el-alert`：主文案 = 信封 `message`；
   次要样式显示 `code` 与 `request_id`；
2. 网络故障（后端没起）⇒ **可读文案**，不白屏；
3. 文档回填：
   * `docs/development/README.md` —— Phase 1.3 行状态 + 阶段文档登记；
   * 根 `README.md` —— Phase 1.3 行状态；
   * `CLAUDE.md` §5.7 —— 6 项口径**已在本阶段落地**；
   * `CLAUDE.md` §7.2 —— 前端依赖与测试口径；
   * `docs/adr/README.md` —— 登记 ADR-0040。

**验收**

* `npm run build` / `npm run type-check` / `npm test` 全绿；
* `npm run build` **不产出** `tsconfig.tsbuildinfo` 之外的意外文件；
* `docs/development/README.md` 与根 `README.md` 的 Phase 1.3 状态一致
  （文档一致性守护会校验）。

---

## 必跑测试集

| 改动 | 必跑 |
|---|---|
| T01 | `npm run type-check`、`npm test` |
| T02 | `npm test`（`src/api/*.test.ts`） |
| T03 | `npm test`（`useAuth` 用例） |
| T04 ~ T07 | `npm test`、`npm run build`、`npm run type-check` |
| T08 | 上述全部 + `backend` 的 `tests/unit/test_docs_consistency.py` |

> **后端不动** —— 本阶段**不改任何后端代码**，
> 因此**不跑**后端测试集（除文档一致性守护）。
