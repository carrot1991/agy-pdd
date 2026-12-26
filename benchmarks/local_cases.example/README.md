# 本地真实仓外仓插拔重放集模板（`benchmarks/local_cases/`）

`benchmarks/local_cases/` 已加入 `.gitignore`，用于在本地私有业务仓（Java/Maven、Go、Python、TS 等）上零污染重放真实历史提交，避免任何公司仓库名称、本机路径或业务单测泄露至公开仓库。

## 1. 一键从本地 Git 历史提交提取用例

```bash
# 示例 A：提取 Go 仓历史提交并执行 0-Token 双向校验（base 必失败、target 必通过）
python3 scripts/benchmark.py extract-local-case \
  --repo /path/to/your-go-repo \
  --commit <target_commit_sha> \
  --case-id R-GO-01-sample \
  --title "Local Go replay: sample feature" \
  --tier M --kind feature \
  --test-cmd "go test -race -count=1 ./pkg/..." \
  --parser go_test \
  --verify

# 示例 B：提取 Java/Maven (JDK 17 或 JDK 8) 仓历史提交
python3 scripts/benchmark.py extract-local-case \
  --repo /path/to/your-java-repo \
  --commit <target_commit_sha> \
  --case-id R-JAVA-01-sample \
  --tier M --kind feature \
  --env "JAVA_HOME=/Library/Java/JavaVirtualMachines/zulu-17.jdk/Contents/Home" \
  --test-cmd "mvn -s /path/to/settings.xml -o -pl service-module test -Dtest=TargetUnitTest" \
  --parser junit \
  --verify

# 示例 C：提取带独立虚拟环境的 Python 仓历史提交（只读软链 .venv）
python3 scripts/benchmark.py extract-local-case \
  --repo /path/to/your-python-repo \
  --commit <target_commit_sha> \
  --case-id R-PY-01-sample \
  --tier M --kind bugfix \
  --symlink .venv \
  --test-cmd ".venv/bin/python -m pytest -q tests/test_target.py" \
  --parser pytest \
  --verify
```

## 2. 批量 0-Token 双向验证与端到端运行

```bash
# 校验全部本地用例（base_commit 必失败，target_commit 必通过）
python3 scripts/benchmark.py validate-cases \
  --cases-dir benchmarks/local_cases \
  --suite local-real \
  --verify-target

# 按四档运行对比评测
python3 scripts/benchmark.py run \
  --cases-dir benchmarks/local_cases \
  --suite local-real \
  --arms baseline:neon-high,pdd:lean,pdd:economy,pdd:balanced,pdd:quality \
  --repeats 3 --workers 3
```
