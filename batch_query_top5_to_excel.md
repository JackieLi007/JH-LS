# 批量查询与 Top5 导出使用说明

[`batch_query_top5_to_excel.py`](./batch_query_top5_to_excel.py) 可以从系统与单机故障表中随机抽样，逐条查询并将 Top5 结果导出到 Excel，同时在终端汇总 Top1 和 Top5 命中率。普通清单、FMEA 表和 TXT 仍按原顺序逐条查询并导出 Top5。

## 快速开始

在项目根目录 `JH` 打开 PowerShell。先确认 Neo4j 和项目后端正在运行。若只启动后端，可在另一个终端执行 `python -m backend.app` 并保持运行。脚本默认直接请求 `http://127.0.0.1:5001/api/query`，无需打开网页。

### 系统与单机故障表抽样测试

将路径换成已有的 `.xlsx` 或 `.csv` 文件。脚本在内存中抽样，不另存抽样数据，也不修改原文件。默认只在原文件所在目录生成一份查询结果 `<文件名>_top5.xlsx`。例如，输入 `故障表.xlsx` 时，输出为 `故障表_top5.xlsx`。

```powershell
# 自动识别表头，六列合计随机抽取最多 200 条
python .\batch_query_top5_to_excel.py ".\故障表.xlsx"

# 固定随机种子，便于用相同样本对比多次查询
python .\batch_query_top5_to_excel.py ".\故障表.xlsx" --mode ontology --seed 42 -o ".\结果\固定抽样_top5.xlsx"

# 只从单机级故障现象列抽取 20 条
python .\batch_query_top5_to_excel.py ".\故障表.xlsx" --mode 单机级故障现象 --sample-size 20 -o ".\结果\单机级故障现象_top5.xlsx"
```

脚本按表头定位 **系统、系统级故障模式、系统级故障现象、单机、单机级故障模式、单机级故障现象** 六列，忽略排故流程和其他列。六列可调换顺序。自动识别或指定 `--mode ontology` 时需要六列齐全，也可用 `--mode` 指定其中一列。默认读取第一张工作表，可用 `--sheet` 选择其他工作表。

每个非空单元格是一次独立查询。同列的相同文本去重，跨列同名的文本分别测试。候选不足抽样数量时全部测试。比如“单机级故障现象”列里有“伺服机构不动作”，请求体就是 `{"text":"伺服机构不动作"}`。来源列只用于核对返回层级，不传给后端。

终端显示每条查询的来源列、第一候选和命中名次，最后汇总有候选、无候选的条数以及 Top1、Top5 命中率。候选的 `name` 与查询文本一致（忽略空白和大小写）且 `level` 与来源列相同才算命中。两个命中率的分母都是本次抽取的查询总数。该指标只核对节点名称和层级，无法区分同层级下同名的不同节点。

### 其他输入的 Top5 导出

先查看可用图谱，再用一条故障描述试跑。两条命令都无需准备输入文件。

```powershell
python .\batch_query_top5_to_excel.py --list-graphs
python .\batch_query_top5_to_excel.py --symptom "通电后阀门打不开" -o ".\结果\试查.xlsx"
```

看到“已生成”后，打开终端显示的文件路径。批量测试时，从下面三条命令中选一条，将示例路径换成自己的文件路径。

```powershell
# 读取表格的“设备名称”列
python .\batch_query_top5_to_excel.py ".\清单.xlsx" --mode device

# 读取同一张表的“故障现象”列
python .\batch_query_top5_to_excel.py ".\清单.xlsx" --mode symptom

# 读取 TXT，每行一条查询
python .\batch_query_top5_to_excel.py --txt ".\查询.txt"
```

## 准备输入

### 从普通清单选择一列

支持 `.xlsx` 和逗号分隔的 `.csv`。表中只需有本次要查询的列。假设 `清单.xlsx` 的内容如下。

| 序号 | 设备名称 | 故障现象 |
| --- | --- | --- |
| 1 | 电磁阀 | 通电后阀门打不开 |
| 2 | 1号泵 | 出口压力持续下降 |
| 3 | 电磁阀 | |

| 选择方式 | 本例实际发出的查询 | 默认输出 |
| --- | --- | --- |
| `--mode device` 或 `--mode 设备名称` | 电磁阀 → 1号泵 → 电磁阀 | `清单_top5.xlsx` |
| `--mode symptom` 或 `--mode 故障现象` | 通电后阀门打不开 → 出口压力持续下降 | `清单_故障现象_top5.xlsx` |

**一次只查一列。** 想对比两种结果，分别运行上面的两条表格命令。设备名和故障现象不会自动拼接。默认 `auto` 模式会自动识别表头，同一行有两列时优先选择“设备名称”。

- 脚本从上往下查找表头，忽略表头中的空格和换行。所选列名在表头行中应当唯一。
- 默认读取第一张工作表。若数据在其他工作表，用 `--sheet` 指定工作表名称。
- 按原顺序查询，去掉每项首尾空白，跳过空值，保留重复项。空单元格不会用上一行内容补齐。

```powershell
python .\batch_query_top5_to_excel.py ".\清单.xlsx" --sheet "故障记录" --mode symptom
python .\batch_query_top5_to_excel.py ".\清单.csv" --mode device -o ".\结果\设备查询.xlsx"
```

### 直接使用 FMEA 表

无需修改原表的列名。以工作表 `样例数据` 为例，脚本按表头定位数据，调整列的顺序也能读取。

| 查询内容 | 示例源列 | 命令参数 | 导出首列 |
| --- | --- | --- | --- |
| 设备 | A 列“系统树节点” | `--mode device` 或 `--mode 系统树节点` | 设备名称 |
| 故障模式 | C 列“故障模式名称” | `--mode symptom` 或 `--mode 故障模式名称` | 故障现象 |

将示例路径换成实际文件路径。下面两条命令分别查询两列，结果分开保存。

```powershell
python .\batch_query_top5_to_excel.py ".\样例数据2(1).xlsx" --mode device --sheet "样例数据" -o ".\结果\系统树节点_top5.xlsx"
python .\batch_query_top5_to_excel.py ".\样例数据2(1).xlsx" --mode symptom --sheet "样例数据" -o ".\结果\故障模式名称_top5.xlsx"
```

在这份 FMEA 表中，省略 `--mode` 时默认查“系统树节点”。如果同一行还包含普通清单表头，`auto`、`device` 和 `symptom` 会优先使用对应的普通列。要精确指定 FMEA 列，可直接使用 `--mode 系统树节点` 或 `--mode 故障模式名称`。

每行只把选中列的非空内容发给 `/api/query`，不拼接功能、故障原因或影响等字段。即使同一设备对应多条故障记录，设备查询也会保留每一行。

### 从 TXT 逐行读取

`查询.txt` 可以混写设备名和故障描述。每个非空行都会发起一次查询，第一行也会参与查询，请勿添加表头、序号或注释。

```text
电磁阀
通电后阀门打不开
1号泵
出口压力持续下降
```

默认设置下，直接传入 `.txt` 路径也可以。示例会在输入文件旁生成 `查询_top5.xlsx`。

```powershell
python .\batch_query_top5_to_excel.py ".\查询.txt"
```

TXT 和 CSV 支持 UTF-8、带 BOM 的 UTF-16 以及 GB18030。也可以将文件路径替换为 `-`，从标准输入逐行读取文本。

### 不准备文件时直接查询

用 `--device` 或 `--symptom` 传入内容。同一种参数可重复使用，脚本会按出现顺序查询。

```powershell
python .\batch_query_top5_to_excel.py --device "电磁阀" --device "1号泵"
python .\batch_query_top5_to_excel.py --symptom "出口压力持续下降" --detail
```

`--device`、`--symptom`、`--txt` 和 `--mode` 每次只能选一种。前三种参数已经指定了输入，不能再附加位置参数中的文件路径或 `--sheet`。

## 固定配置与常用参数

经常使用同一份清单时，可以在脚本顶部填写默认值。当前文件路径保留为空，使用命令行传参时无需修改源码。

```python
INPUT_FILE = r''
INPUT_MODE = 'auto'
GRAPH_DATABASE = ''
```

例如，将 `INPUT_FILE` 改为 `r'D:\测试数据\清单.xlsx'`，将 `INPUT_MODE` 改为 `'symptom'`，随后直接执行 `python .\batch_query_top5_to_excel.py` 即可。命令行传入的文件、模式和图谱优先于对应配置。

| 参数 | 用途 |
| --- | --- |
| `--mode` | 可选 `auto`、`ontology`、`device`、`symptom`、`txt` 或上文支持的中文列名，默认取 `INPUT_MODE` |
| `--sample-size` | 系统与单机故障表的抽样总数上限，默认为 200，须为正整数 |
| `--seed` | 固定抽样随机种子，便于对相同输入重复测试 |
| `--list-graphs` | 列出已登记的数据库名、图谱名称和可用状态，然后退出 |
| `--graph` 或 `--database` | 填上一步列出的**数据库名**。省略时取 `GRAPH_DATABASE`，留空使用后端默认图谱 |
| `--detail` | 在候选单元格中追加接口返回的匹配方式、节点 ID、层级、所属对象、分数、置信度和关键词，便于区分同名节点 |
| `-o` 或 `--output` | 指定输出的 `.xlsx` 路径。脚本会自动创建缺少的父目录 |
| `--api-url` | 指定后端根地址或完整的查询地址。传入根地址时会自动补上 `/api/query` |
| `--api-timeout` | 每条查询的超时秒数，默认 60 秒 |
| `-h` 或 `--help` | 查看命令行帮助和示例 |

如果 `--list-graphs` 列出的目标数据库名为 `neo4j`，可以这样导出带匹配详情的结果。

```powershell
python .\batch_query_top5_to_excel.py ".\清单.xlsx" --mode symptom --graph neo4j --detail --api-timeout 120 -o ".\结果\故障现象明细.xlsx"
```

## 查看导出的 Top5

结果文件只有一个 `Top5` 工作表，每条查询占一行。第一列是查询文本，系统与单机故障表的首列表头为“抽样查询内容”，后面五列为 `top1` 至 `top5`。候选顺序与后端一致，不足五项时其余单元格留空。终端显示“未匹配”时，脚本保留该行并继续下一条。

从文件读取查询时，结果默认保存在输入文件所在目录。直接传入设备名或故障描述时，默认在当前工作目录生成 `设备名称_top5.xlsx` 或 `故障现象_top5.xlsx`。使用标准输入时，默认在脚本所在目录生成 `query_top5_results.xlsx`。

> **重复运行会覆盖同名结果文件。** 若要保留不同图谱、工作表或批次的结果，请用 `-o` 分别命名。输出路径不能与输入文件相同。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| 提示填写 `INPUT_FILE` | 在命令中传入文件路径，或用 `--device`、`--symptom` 直接查询 |
| 未找到指定列或列名重复 | 核对 `--sheet` 和 `--mode`。所选列名应在同一表头行中各出现一次 |
| 读取 Excel 时找不到 `import_fault_graph.py` | 保留项目中的 `Rocket Fault/import_fault_graph.py`，脚本复用其中的 Excel 解析器 |
| 无法连接后端或图谱不可用 | 用 `--list-graphs` 检查连接。连接失败时核对后端地址和端口，图谱不可用时检查 Neo4j 服务及后端连接配置 |
| 中途报错，未生成新文件 | 脚本在全部查询完成后统一写入。连接超时、图谱选择错误等会中止本批次，排除问题后重新运行 |
| 写出时提示权限不足 | 关闭已打开的同名 Excel 文件，或用 `-o` 指定可写的新路径 |
