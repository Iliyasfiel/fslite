# fslite 架构

## 文件与职责

```text
.
├── monthly.html / monthly.js / monthly_charts.js / monthly.css
├── monthly_server.py / monthly_bi.py / monthly_import.py
├── publish_monthly.py
├── index.html / dashboard.js / dashboard.css / bi.py / server.py / local_bridge.py
├── metrics.html / metrics.js / metrics.css / metrics_server.py / benchmark_metrics.py
├── base.css / tokens.css
├── test_bi.py / test_monthly_bi.py
├── data/
└── imports/
```

| 入口 | 职责与依赖 |
| --- | --- |
| [月度页面](monthly.html) | 静态 HTML 加载交互和图表脚本。交互通过页面 MCP 接口发出请求。 [调用点](monthly.js#L32) |
| [月度 MCP 服务](monthly_server.py) | Magpie 以 stdio 启动 Python。服务注册只读工具和写工具，调用模板、明细、趋势及导入实现。 [工具注册](monthly_server.py#L10) |
| [月度存储与查询](monthly_bi.py) | 定义 DuckDB 表、模板配置、分页查询和同比。数据库路径以代码文件位置为基准。 [建表](monthly_bi.py#L49) · [趋势查询](monthly_bi.py#L256) |
| [Excel 导入](monthly_import.py) | 管理上传、严格表头匹配、数值解析、重复预检和提交。 [预检](monthly_import.py#L246) · [提交](monthly_import.py#L278) |
| [发布脚本](publish_monthly.py) | 通过 Magpie 本机 Artifact stdio 工具提交页面、静态资源和 MCP 清单。 |
| [销售演示](bi.py) | 使用独立销售库和示例工作簿。 [销售工具](server.py) 和 [回环预览](local_bridge.py) 共用销售导入与查询。 |
| [规模测速](metrics_server.py) | 查询独立合成指标库。 [压测脚本](benchmark_metrics.py) 生成测试数据后测量批量导入和查询。 |

## 运行与维护

- 启动和发布命令见 [README.md](README.md#本机启动)。正式版不运行单独的 HTTP 应用服务器。Magpie 负责页面、授权和 MCP 路由，DuckDB 嵌入 Python 进程。
- Python 依赖范围在 [requirements.txt](requirements.txt)，当前没有依赖锁文件。页面使用原生 JavaScript 和 CSS，无前端编译步骤。测试由根目录的 `test_*.py` 通过 `unittest` 运行。
- 销售演示在旧版 Magpie 上可通过 `local_bridge.py` 预览。该进程固定绑定 `127.0.0.1:38456`，服务有限的静态文件和同源请求。
- 交互测速库可在仓库根运行 `.\.venv\Scripts\python.exe metrics_server.py seed` 生成。自动压测使用临时目录并在运行结束时清理。

## 存储与配置

- 正式数据保存在 `data/monthly-bi/monthly.duckdb`。服务启动时执行 [初始化](monthly_bi.py#L49)，首次创建默认配置。后续以库内保存的配置和版本为准。
- `metric_facts` 按期数、公司编码、指标编码设置主键。第四维口径存于 10 个固定数值槽位。配置决定已用槽位的列名、图表角色和数值格式。
- `import_batches` 保留文件名、摘要、批次处理方式和数量。事实行记录批次与 Excel 源行号。`previews` 和 `staged_rows` 保存待确认导入，文件暂存在 `data/monthly-bi/uploads/`。
- 新上传时清理过期暂存及上传文件。Git 只同步源码和文档，本机数据库备份由使用者管理。

## 数据流与导入状态

下表描述正式版导入的主路径和分支。 [页面调用顺序](monthly.js#L399) · [提交事务](monthly_import.py#L278)

| 状态 | 行为与后续 |
| --- | --- |
| 上传 | 页面分块把工作簿交给 MCP。服务使用随机编号保存文件，同一块允许安全重试。 |
| 预检 | 校验表头、期数、公司、指标和数值，再将有效行写入暂存。校验失败不产生事实行。 |
| 待确认 | 发现库内或文件内重复时显示计数和样例，等待跳过、覆盖或取消。数据或配置变化后需要重新预检。 |
| 已提交 | 明细与批次记录在同一事务写入。再次提交同一编号会返回原有结果。 |
| 已取消 | 清理临时上传和暂存数据。 |

明细和趋势工具对数据库使用只读连接。页面将结果渲染为可分页表格与趋势图。 [明细](monthly_bi.py#L234) · [图表绘制](monthly_charts.js#L19)
