# 宽异常第二轮：把 `utils/` 往下压 12 条（#122）

日期：2026-12-02。第一轮（#490）建立了「核心零容忍 + 其余棘轮」，这一轮开始压棘轮。

## 目标与做法

`utils/` 41 条宽 handler。只收窄**能证明**捕获类型的那一类——操作本身只可能抛特定异常：

| 操作 | 原来 | 现在 |
|---|---|---|
| `path.read_text(...)` | `except Exception` | `except OSError`（lsp 额外加 `UnicodeError`，因为编码错误不是 OSError） |
| `json.loads(...)` | `except Exception` | `except ValueError` |
| 读配置 + `float()` | `except Exception` | `except (OSError, ValueError, TypeError)` |

不碰的：jedi 调用（第三方库抛什么无法证明）、逐文件收集错误的 rename 循环
（宽是有意的：一个文件失败不该中断其余文件）、JSON 之后的兜底格式化。

## 结果

```
373 → 361    （12 条收窄：ast_analyzer 2、code_index 2、lsp_provider 5、deepseek_cache 1、llm_client 1、refactor 1）
```

## 两次被测试拦下的收窄（这条比数字重要）

我把 `weather.py` 的 curl 回退从 `except Exception` 收窄成
`except (OSError, subprocess.SubprocessError)`，看起来完全合理——它包的就是 `subprocess.run`。

`tests/test_weather_tool.py::test_curl_fallback_reports_unexpected_exception` 立刻失败：
它 monkeypatch 了 `subprocess.run` 让它抛 **RuntimeError**，断言工具**报告**这个失败而不是崩溃。

也就是说：那条宽 catch 不是偷懒，是**故意**的——回退路径必须是「报告失败」，而不是把意外抛给调用方。
于是恢复宽 catch，并给它写上理由：

```python
# broad-ok: 回退路径必须报告失败而不是抛给调用方（含非 OSError 的意外）
except Exception as e:
```

这个例子说明「宽 = 坏」是错的判断方式。**宽只有当没人说得清为什么宽的时候才是坏**，
而说得清的方式就是那句注释——或者一条会失败的测试。

第二条：`deepseek_cache._load_pricing` 从 `except Exception` 收到
`(OSError, ValueError, TypeError)`，读一个写坏的 YAML 配置时测试直接炸出
`yaml.parser.ParserError` —— **PyYAML 的错误不是 ValueError**。补上 `yaml.YAMLError`
（parser / scanner / reader 各自成类），行为恢复成「坏配置 → 用默认定价」。

两次都是同一个形状：**收窄的方向对，例外类型猜错**。测试是唯一能告诉我这件事的地方，
因为没人会记得 PyYAML 的异常层级。

## 棘轮现在会自己说话

`scripts/check_broad_except.py` 的 `RATCHET` 从 373 改到 361。它只允许变小：
下一个人再收窄一条就该顺手改数字，改不动就说明他加了新的宽 catch。
