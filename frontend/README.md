# Enterprise Agent · 前端

Vue 3 + TypeScript + Element Plus 的**最小聊天前端**（Phase 1.3）。

## 定位

**能登录、能建会话、能列会话、能发消息、能渲染 Markdown、能展示错误** ——
基线 Phase 1 的六项前端能力，做到这儿为止。

**刻意不含**：SSE 流式接收 / 生成中断 —— 按
[ADR-0027](../docs/adr/0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) D2
**后置 Phase 2 切片 C**。

**不含**：完整管理后台（Phase 6）、审批 UI（CLAUDE.md §5.5）、
会话重命名 / 删除（无后端端点）。

技术选型与状态边界见
[ADR-0040](../docs/adr/0040-phase-1.3-minimal-chat-frontend-stack-and-state.md)。

## 命令

```bash
npm ci              # 按 lock 文件安装（干净检出用这个）
npm run dev         # 开发服务器，默认 http://localhost:5173
npm run build       # 类型检查 + 打包到 dist/
npm run preview     # 预览打包产物
npm run type-check  # 只跑类型检查
npm test            # 前端单元测试（vitest）
```

> **地址用 `localhost` 而不是 `127.0.0.1`** —— Vite 默认绑定 `localhost`，
> 在 macOS 上它解析到 IPv6 的 `::1`；直接写 `127.0.0.1:5173` 会连不上。

## 与后端联调

开发服务器把 `/api` 与 `/health` **代理**到后端（默认 `http://127.0.0.1:8000`）。
换地址用环境变量，**不要改代码**：

```bash
EA_API_PROXY_TARGET=http://192.168.1.10:8000 npm run dev
```

> **为什么这里直接读环境变量** —— `EA_API_PROXY_TARGET` 是**构建期**的
> 代理目标（只进 `vite.config.ts`，不进打包产物），与后端
> `Settings` 那套「进程级配置唯一入口」不是一回事 —— 后端那条纪律
> 约束的是**应用进程**读配置，前端构建配置由 Vite 自己的机制承载。
> 若要改前缀（如 `VITE_`），改 `vite.config.ts` 一处即可。

后端本身按 `deploy/compose/compose.yaml` 启动（见仓库根 `CLAUDE.md` §11）。

**需要一个能登录的账号** —— 用种子脚本建（口令从环境变量读，
**仓库里没有默认口令**）：

```bash
cd backend && EA_DATABASE_URL=... EA_SEED_TENANT_CODE=acme \
  EA_SEED_ADMIN_USERNAME=alice EA_SEED_ADMIN_DISPLAY_NAME=爱丽丝 \
  EA_SEED_ADMIN_PASSWORD='...' uv run python ../scripts/seed_data.py
```

## 版本锁定

`package.json` 用**精确版本**（不带 `^` / `~`），`package-lock.json` 纳入版本控制 ——
理由与 Python 侧一致（`backend/uv.lock` 纳入版本控制）：构建结果可复现。

## 目录结构

```text
frontend/
├── package.json / package-lock.json
├── tsconfig.json
├── vite.config.ts        # 开发代理与构建配置
├── vitest.config.ts      # 前端测试配置（jsdom 环境）
├── index.html
└── src/
    ├── main.ts           # 应用入口（Element Plus 全量注册 + 先恢复认证态）
    ├── App.vue           # 应用外壳 —— 只有路由出口
    ├── env.d.ts
    ├── router/index.ts   # 两条路由 + 认证守卫
    ├── api/
    │   ├── client.ts     # fetch 封装 + 统一错误信封解析
    │   ├── auth.ts       # 登录
    │   ├── sessions.ts   # 四个会话端点
    │   ├── health.ts     # 探活
    │   └── types.ts      # 对话契约类型
    ├── composables/
    │   └── useAuth.ts    # 认证态（sessionStorage + 过期判定）
    ├── utils/
    │   └── session-title.ts  # 会话标题派生
    ├── views/
    │   ├── LoginView.vue
    │   └── ChatView.vue
    ├── components/
    │   ├── SessionSidebar.vue
    │   ├── MessageThread.vue
    │   └── MessageBubble.vue
    └── styles/main.css
```

## 两条安全边界

* **Markdown 渲染禁用内嵌 HTML**（`markdown-it` 的 `html: false`）——
  渲染结果经 `v-html` 注入 DOM；开启 HTML 解析会让**模型输出与用户输入**
  里的 `<script>` 被当作 HTML 执行。ADR-0040 D3。
* **令牌只落 `sessionStorage`**（键 `ea.auth.session`），**不落 `localStorage`** ——
  跨会话长期驻留的令牌会被同机其它脚本读到。ADR-0040 D5。

## 尚未做（明确不做）

* SSE 流式接收 / 生成中断 —— Phase 2 切片 C；
* 会话重命名 / 删除 —— 无后端端点；
* 国际化 / 主题定制 —— 无实际需求前不做；
* CI 门禁接入前端构建 —— 独立决策，等前端稳定后再议。
