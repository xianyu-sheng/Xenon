# DeepSeek Harness 插件市场索引

DSH 的 **Discover** 页读的是「插件市场索引」——一个 JSON 文件（format 1），
列出可安装的 bundle。用户加一次索引源，之后就能搜到、点装。

## 这个文件是生成的，不要手改

```bash
python integrations/dsh-market/make_index.py          # 用 HEAD 的 commit
```

git 源的索引**必须钉一个 40 位 commit**，所以插件一改索引就过期。
发版时重跑上面这条命令，把新 `index.json` 一起发出去。

## 格式是怎么确定的（不是猜的）

从 DSH 自己的安装包里读出来的校验器 `@deepseek-ai/dsh-plugin-market-index`（0.2.1-rc.5）：

| 约束 | 我们遵守的方式 |
| --- | --- |
| `format` 必须是 `1` | 固定 |
| `title` / `description` 可以是字符串或语言表，但语言表**必须含 `en`** | `{"en": …, "zh": …}` |
| `name` 必须是合法 npm 包名、且不重复 | `dsh-plugin-xenon` |
| `versions[].version` 必须是精确 SemVer | `0.1.0` |
| `versions[].publishTimestamp` 必须是 Unix 秒（整数） | 生成时取当前时间 |
| git 源：`url` 必须 https、≥2 段路径、不是 tarball；`commit` 必须 40 位小写十六进制 | 生成时取 `git rev-parse HEAD` |
| `path`（包目录）只能是 `[A-Za-z0-9._@+-]` 段，不能有 `.`/`..` | `integrations/dsh-plugin-xenon` |
| `metadata.category` / `labels` 必须引用索引里声明过的 id | 索引里声明了 `verification` / `evidence` |

**用它的校验器验过**（换版本后可以自己再跑一遍）：

```bash
node --input-type=module -e '
import { parseMarketIndex } from "<从 app.asar 解出来的 @deepseek-ai/dsh-plugin-market-index/lib/index.js>";
import fs from "node:fs";
console.log(parseMarketIndex(JSON.parse(fs.readFileSync("integrations/dsh-market/index.json","utf8")),
  "https://raw.githubusercontent.com/xianyu-sheng/Xenon/main/integrations/dsh-market/index.json").plugins[0].name);
'
```

（`tests/test_dsh_market_index.py` 用 Python 复核同一批约束，这样 CI 不依赖 node。）
