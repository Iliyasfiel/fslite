# fslite 协作说明

## 开工

- 从仓库根目录开始，先用 `git status --short --branch` 确认分支和已有修改。
- 先读 [README.md](README.md) 的「本机启动」，再用 [ARCHITECTURE.md](ARCHITECTURE.md) 定位正式版、演示或压测入口。
- 涉及导入、模板字段或同比语义时，对照架构文档的「数据流与导入状态」和 [月度指标测试](test_monthly_bi.py)。

## 验证

从仓库根目录执行下列命令。前端命令使用 Node.js。

```powershell
.\.venv\Scripts\python.exe -m unittest -v
node --check monthly.js
node --check monthly_charts.js
```

修改 Magpie 接入或页面交互时，额外从本机 Artifact 验证受影响的路径，覆盖实际授权、输入和结果。测试真实导入行为时，用临时库或演示库。

## 交付

- 简述用户可见变化、实际运行的检查和仍待验证的路径。以运行结果、错误原文或代码位置为依据。
- 提交前查看 `git diff --cached --stat` 与 `git diff --cached --check`。源码、文档和测试可入库，本机数据、上传原件及凭据留在工作区之外的个人环境或 Git 忽略目录内。
