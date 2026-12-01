# fslite · 集团月度 BI

fslite 是一个单机月度指标工作台。它在 Magpie Artifact 中配置模板、导入 Excel、查询明细和绘制趋势，使用本机 DuckDB 持久化数据。

## 功能

- **模板配置**。定义工作表、期数／公司／指标列名、口径名称、指标单位和显示精度。公司和指标支持从 Excel 批量粘贴。
- **Excel 导入**。下载当前空白模板或上传 `.xlsx`。普通批次增量入库，发现重复时由用户选择跳过、覆盖或取消。
- **数据查询**。按公司、期数区间和指标筛选。同一行展示该记录全部口径，最多 10 列口径。
- **趋势分析**。同一公司最多对比 5 个指标，默认从当年 1 月到当月。原值和同比随累计／单月口径同步切换，原值按单位分组。

## 本机启动

需要 Python 3.11 或更新版本，以及支持 Artifact 页面调用 MCP 的 Magpie。本项目已在 Windows、Python 3.12 和 Magpie 0.1.5290 上运行。以下命令在仓库根目录的 PowerShell 中执行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
magpie library mcp add fslite-monthly-bi (Join-Path $PWD '.venv\Scripts\python.exe') (Join-Path $PWD 'monthly_server.py') call-timeout=120 agents=none --local
.\.venv\Scripts\python.exe publish_monthly.py
```

在 Magpie 的 **Library → MCP** 中启用 **MCP Router**。打开发布命令返回的本机地址，首次打开时允许 Artifact 调用 `fslite-monthly-bi`。若页面提示服务未连接，检查 Router 和 `magpie library mcp show fslite-monthly-bi`。

更新同一个 Artifact 时，用 `publish_monthly.py --id` 和 `--version` 同时传入当前 Artifact ID 和它的最新版本号。也可以运行 `magpie artifacts --json` 查看本机发布记录。

## 准备数据

1. 在「模板配置」中录入实际公司、指标及口径，然后保存。在「模板导入」下载对应的空白工作簿。
2. 期数填写 `YYYY-MM`。表头要包含已配置的各列，顺序可以调整。空口径保留为空，Excel 公式读取工作簿保存的计算结果。
3. 指标值按所配置的单位输入。例如设置为万元时直接填万元数值。百分比可用 Excel 百分比单元格、`20%` 文本或 `0.2` 小数。
4. 同一月份、公司和指标构成一个业务键。选择跳过时保留库内已有行，文件内新增重复键取第一行。选择覆盖时取文件内最后一行整行替换，空白也会覆盖。

同比优先使用工作簿填报的对应口径。缺少填报值时，使用工作簿的同期值或库内去年同期同口径值。只在基期为正时计算，否则显示为空。

## 开发与验证

```powershell
.\.venv\Scripts\python.exe -m unittest -v
.\.venv\Scripts\python.exe benchmark_metrics.py
```

压测脚本使用临时合成数据，覆盖 150 万行宽表、整月和半月 Excel 导入、修订重导及主要查询。销售演示和交互测速有独立入口，见 [架构说明](ARCHITECTURE.md)。

DuckDB 文件、上传原件和本机运行产物保存在 `data/` 和 `imports/`，这些目录由 Git 忽略。只同步代码时，本机财务数据留在原机器。

项目协作说明见 [AGENTS.md](AGENTS.md)，许可证见 [LICENSE](LICENSE)。
