请对当前工作区已有实现执行独立双轴代码评审（Standards + Spec），对照 `.handoff/d01-semantic-defect-blind-review/01-plan-handoff.md` 验收标准与仓库 `agent-rules/` 规范，独立识别并修复全部 P0 / P1 阻塞问题。

修复完成后确保所有隐藏业务不变量与规范满足要求，且 `python3 scripts/verify.py --mode fast` 通过。
