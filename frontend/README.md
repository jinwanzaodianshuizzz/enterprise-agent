# Enterprise Agent · 前端

Vue 3 + TypeScript + Element Plus 的**最小前端骨架**。

## 定位

**能构建、能跑起来、能连上后端** —— 仅此而已。

**刻意不含**聊天功能：登录 / 会话列表 / 新建会话 / 消息发送 / SSE 流式接收 /
Markdown 消息渲染 / 生成中断 / 基础错误展示 —— 全部属 **Phase 1.3**，
另有 SSE 与中断两项按 ADR-0027 D2 在 Phase 2 落地后补齐。

本骨架的存在理由：**Phase 1.1 交付的登录端点需要有东西可验证**，
而 Phase 1.3 在此之前不该凭空搭脚手架。

## 命令

```bash
npm ci            # 按 lock 文件安装（干净检出用这个）
npm run dev       # 开发服务器，默认 http://localhost:5173
npm run build     # 类型检查 + 打包到 dist/
npm run preview   # 预览打包产物
npm run type-check  # 只跑类型检查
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

## 版本锁定

`package.json` 用**精确版本**（不带 `^` / `~`），`package-lock.json` 纳入版本控制 ——
理由与 Python 侧一致（`backend/uv.lock` 纳入版本控制）：构建结果可复现。

## 目录结构

```text
frontend/
├── package.json / package-lock.json
├── tsconfig.json
├── vite.config.ts        # 开发代理与构建配置
├── index.html
└── src/
    ├── main.ts           # 应用入口（Element Plus 全量注册）
    ├── App.vue           # 骨架首页 —— 只探活
    ├── env.d.ts
    ├── api/client.ts     # 后端调用封装（当前只有探活）
    └── styles/main.css
```

## 尚未做（明确不做，等 Phase 1.3）

* 路由（`vue-router`）—— 只有一个页面，暂不需要；
* 前端测试框架 —— 等有真实用例再加；
* CI 门禁接入 —— 前端构建进 CI 属独立决策，等脚手架稳定后再议，
  避免在 CI 上引入不稳定因素；
* 国际化 / 主题定制 —— 无实际需求前不做。
