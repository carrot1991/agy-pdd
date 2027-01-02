# 本地校验、版本发布与参与贡献

> 返回 [README](../README.md) · 查看 [变更日志](../CHANGELOG.md)

---

## 本地校验与回归测试

本插件采用纯 Python 3.10+ 标准库实现（零外部依赖），内置完整的结构校验、状态机 E2E 回归与基准测试单测套件：

```bash
# 运行完整插件结构校验与 40 组 E2E 回归测试
python3 scripts/validate_plugin.py

# 检查版本号同步与 CHANGELOG 一致性（同时执行全量校验）
python3 scripts/release.py check

# 单独运行基准测试引擎离线单元测试
python3 -m unittest discover -s benchmarks/tests -v
```

---

## 版本管理与发布

本项目遵循 **[语义化版本（SemVer 2.0.0）](https://semver.org/lang/zh-CN/)** 与 **[Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)** 规范：

- **单一真相源（SSOT）**：[`plugin.json`](../plugin.json) 的 `version` 字段为唯一版本源；`handoff_mcp_server.py` 运行时自动读取，`validate_plugin.py` 与 `release.py` 自动校验全部入口文件、README 徽章与 `CHANGELOG.md` 同步一致。
- **变更记录**：全部版本演进明细统一维护在 [`CHANGELOG.md`](../CHANGELOG.md)，主 README 仅保留最新版本的精简亮点摘要。

### 标准发版流程

```bash
# 1. 一键升级版本号（支持 patch | minor | major | X.Y.Z），同步更新全部文件与 CHANGELOG 骨架
python3 scripts/release.py bump patch

# 2. 补充 CHANGELOG.md 中新版本的变更条目（及 README.md 最新动态摘要）

# 3. 执行版本一致性检查与全量 E2E 校验
python3 scripts/release.py check

# 4. 提交改动并打 Tag / 推送发布
python3 scripts/release.py publish
```

---

## 参与贡献

欢迎通过 Issue 或 Pull Request 参与共建：

1. Fork 本仓库并创建特性分支（如 `feat/xxx` 或 `fix/xxx`）。
2. 保持零外部依赖约束（仅使用 Python 3.10+ 标准库），为新能力或 Bug 修复补充对应的 E2E / 单元测试。
3. 提交前确保 `python3 scripts/validate_plugin.py` 与 `python3 scripts/release.py check` 全部通过。
4. 若修改了工作流参数或路由策略，请同步更新 [docs/configuration.md](configuration.md) 或 [docs/architecture.md](architecture.md)。
