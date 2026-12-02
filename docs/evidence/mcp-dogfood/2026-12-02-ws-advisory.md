# `ws` 高危：不是 lockfile 报警，是**被打进了发布产物**

日期：2026-12-02。Dependabot 告警 1：`ws: Memory exhaustion DoS via unbounded
automatic pong responses`，severity high，影响 `>= 8.0.0, < 8.23.0`，修复版 8.23.0。

## 它到底在哪

```
frontend/package-lock.json  node_modules/ws  8.22.2   （影响范围之内）
依赖链                      ink@5.2.1 → ws@^8.18.0       （运行时依赖，不是 dev）
```

关键的一步是**别停在 lockfile**：这个仓库的 wheel 会把前端打成**一个自包含的
bundle**（`xenon/frontend/assets/xenon-ui.js`，esbuild 把 ink/react 全部 inline），
所以 `node_modules` 里的 `ws` 会被**复制进发布产物**。

```
$ grep -c "Sec-WebSocket-Key" xenon/frontend/assets/xenon-ui.js
6
```

也就是说：Dependabot 报的是一条 lockfile 告警，实际影响面是**每一个装了这个 wheel 的用户**。

## 修法

1. `frontend/package.json` 加 `overrides: {"ws": "^8.23.1"}`——不只「现在升级」，
   而是让将来任何一次 `npm install` 都不能把 8.22.x 装回来（`ink` 的 `^8.18.0` 仍满足）；
2. 重新生成 lockfile → `ws 8.23.1`；
3. **重建 bundle**（`npm run build:release` + `scripts/build_frontend_assets.py`），
   否则源码修好了、发出去的还是旧代码；
4. CI 在 `Frontend (TS)` 里加一步 `npm audit --omit=dev --audit-level=high`：
   只审计**运行时**依赖——因为只有它们会被打进 bundle；dev-only 告警不该把门禁变红。

## 验证

```
node_modules/ws / lock:  8.23.1
npm audit --omit=dev  →  found 0 vulnerabilities
npm test              →  103 pass / 0 fail
npm run typecheck     →  干净
bundle 重建后 Sec-WebSocket-Key 命中 6 → 3（ws 8.23 的实现有变化，不再是旧代码）
```

## 为什么值得记下来

这条告警的教训不是「点一下 Dependabot 的 bump」。是：**这个仓库分发的是一个内联了
运行时依赖的 bundle**，所以「依赖升级」和「发布物更新」是两件事，只做前者会以为修好了。
`xenon/frontend/assets/` 在 `.gitignore` 里（发布流水线自己 stage），更容易让这条链被忽略。
