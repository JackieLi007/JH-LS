# FMEA / FTA 接口

更新于 2026-12-26。

两个接口的路由、查询和返回组装均在 `backend/app.py`，与主应用共用进程和端口，默认端口为 5001。FMEA / FTA 各保留一个推理接口，原有图谱、查询、登录等主应用接口继续保留。

| 接口 | 方法 | 返回内容 |
| --- | --- | --- |
| `/api/fmea/inference-results` | GET / POST | 十个字段组成的 FMEA 记录数组 |
| `/api/fta/inference-results` | GET / POST | 原有 FTA 故障树数组 |

不再注册 `/api/fmea/query`、`/api/fmea/current-fault-modes`、`/api/fta/current-fault-modes`。两个推理接口不要求登录 token。前端可使用相对路径，开发代理默认指向 `http://127.0.0.1:5001`。

## 启动和部署

从完整项目的根目录启动后端。

```bash
cd /opt/offline_pkgs/JH
python -m backend.app
```

也可以在 `backend` 目录执行：

```bash
cd /opt/offline_pkgs/JH/backend
python app.py
```

直接运行 `python -m backend.app` 默认监听 `0.0.0.0:5001`。端口可通过 `FLASK_PORT` 指定，前端开发代理由 `VITE_API_PROXY_TARGET` 指定。部署时保留配套的 `backend/graph_registry.py`、`backend/fault_query_config.py`、`kg_tool` 等项目文件。

此前 `app.py` 导入独立推理模块的注册函数，两个文件版本不一致会导致启动时 `ImportError`。当前两个路由已直接定义在 `app.py`，没有这项导入依赖。在 `JH/backend` 下执行 `python -m backend.app` 找不到 `backend` 包是另一问题，应使用上面的对应命令。

使用主应用同一套环境变量和 `.env` 配置。进程环境变量优先，其次为 `backend/.env`，再其次为项目根目录 `.env`。不再保留推理模块独立的数据库默认地址。部署时应确认原项目配置指向实际图谱数据库。

| 环境变量 | 用途 |
| --- | --- |
| `NEO4J_URI` | Neo4j 连接地址 |
| `NEO4J_USERNAME` | Neo4j 用户名 |
| `NEO4J_PASSWORD` | Neo4j 密码 |
| `NEO4J_DATABASE` | 普通 Neo4j 实例没有图谱登记记录时使用的默认数据库，缺省为 `neo4j` |
| `FAULT_QUERY_CANDIDATE_TOP_K` | 索引候选数量上限，默认 50 |
| `FAULT_QUERY_EXPANSION_ENTRY_LIMIT` | 故障链扩展入口数量上限，默认 8 |

这些检索上限不限制最终 FMEA 关联故障的返回条数。修改配置后重启主应用。

## 选择图谱

通过 `GET /api/graphs` 查看已登记图谱及其 `database`。两个推理接口和普通查询按下列顺序读取图谱选择。

1. 请求头 `X-KG-Database`。
2. URL 参数 `graph`。
3. POST 的 JSON 对象字段 `graphDatabase` 或 `graph`。直接发送数组时可用请求头或 URL 参数。
4. 未指定时使用已登记的默认图谱。

图谱不存在时在进入推理前返回 HTTP 400。批量设备查询脚本也支持 `--list-graphs` 和 `--graph`，它调用的是 `POST /api/query`。

## FMEA 匹配规则

1. 在下表四类节点中通过全文索引召回候选。与完整查询同名的候选优先进入故障链扩展。没有同名候选时使用产品上下文、关键词、模糊匹配和故障链排序。
2. 查询文本为 `productName`、`function` 加上 `text` → `faultMode` → `name` 中第一个非空描述。空值忽略，相同片段去重。GET、POST、批量请求规则一致，例如 `电磁阀 泄漏`；只有产品名称也可以查询。
3. 最匹配实体或故障用于定位所属对象，再返回该对象关联的单机级、系统级故障模式。支持 `存在故障`、`具有故障模式`、`HAS_FAILURE_MODE` 等原有关系别名。实体与故障模式之间名为 `具有` 的关系也可用于查询，例如“单机 → 具有 → 单机级故障模式”。`具有功能`、`具有技术要求` 和普通属性关系仍按原有规则处理。
4. 仅局部读取匹配对象、范围内故障及其邻居和属性值节点，补全十个字段。功能、措施、属性和其他层级节点可提供字段，但不作为匹配入口或扩大故障返回范围。

| 类型 | 支持的节点标签 |
| --- | --- |
| 单机实体 | `单机`、`Machine` |
| 系统实体 | `系统`、`System` |
| 单机级故障模式 | `单机级故障模式`、`UnitFailureMode` |
| 系统级故障模式 | `系统级故障模式`、`SystemFailureMode` |

类型按节点标签判断，不根据名称中是否包含“系统”“单机”判断。产品上下文参与匹配。字段优先读取故障属性，再读取关联节点，缺失时从所属对象补充；调用方提供的非空业务值优先保留，故障模式采用匹配结果。

FMEA 和 FTA 查询均无需加载 BERT 或调用大模型。每个数据库首次使用 FMEA 时创建或检查专用全文索引 `fmea_unit_system_search` 并等待就绪，账号需要相应索引权限。后续请求复用该库的索引，无需全图回写 `searchText`。FTA 先按完整名称匹配，未命中时走普通查询的全文索引，再根据实际因果关系生成树，保留各个原因分支。

## 请求格式

GET 单条：

```text
/api/fmea/inference-results?productName=电磁阀&faultMode=泄漏&id=input-001
```

POST 使用 `Content-Type: application/json`，可传单个对象、对象数组，或在 `items`、`data`、`faultModes`、`result` 任一字段中提供数组：

```json
{
  "id": "input-001",
  "productName": "电磁阀",
  "function": "控制供气",
  "faultMode": "泄漏"
}
```

```json
{
  "items": [
    {"id": "input-001", "productName": "电磁阀", "faultMode": "泄漏"},
    {"id": "input-002", "text": "供电开路"}
  ]
}
```

GET 批量也支持上述数组字段的 URL 编码 JSON，或重复的 `id`、`faultMode` 等参数，按位置对应。单条 GET 和 POST 都支持传入十个 FMEA 业务字段。仅含空白的字符串视为缺失，数值 `0` 会保留为字符串 `"0"`。未匹配时优先保留调用方的 `faultMode`，缺失时依次取 `text` 和 `name`，仅有产品名时故障模式为 `null`。

前端现有 `getFmeaInferenceResults`、`getFtaInferenceResults` 封装使用 GET；POST 可直接请求原地址：

```javascript
const response = await fetch('/api/fmea/inference-results', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ productName: '电磁阀', faultMode: '泄漏' }),
})
const data = await response.json()
```

## 返回格式

公共结构：

```json
{
  "success": true,
  "code": 200,
  "message": "操作成功",
  "result": [],
  "token": null,
  "notifyIcon": null
}
```

FMEA 的 `result` 每条记录恰好包含下面十个字段。`id` 为字符串，其他字段为字符串或 `null`；多个值用 `；` 连接，`singlePoint` 仅为 `A`、`B` 或 `null`。

| 字段 | 内容及来源 |
| --- | --- |
| `id` | 优先回传输入 ID，否则使用匹配记录标识 |
| `productName` | 产品名称属性或所属对象名称 |
| `function` | 功能属性或关联功能节点 |
| `faultMode` | 匹配故障的故障模式属性或名称 |
| `faultReason` | 原因属性或原因关联；缺失时使用指向当前故障的因果前驱 |
| `countermeasures` | 对应措施属性或设计措施节点 |
| `taskPhase` | 任务阶段属性或发生阶段节点 |
| `singlePoint` | 是否单点；是 → A，否 → B，未知或冲突 → null |
| `severityCategory` | 严酷度属性或等级节点 |
| `occurrenceRating` | 发生概率属性或概率等级节点 |

支持中文属性别名以及 `有/HAS` 连接的通用属性和值节点。仅有属性标题、没有实际值时返回 `null`。当前故障导致的后果不作为其原因。不新增分数、候选、内部属性或上级列表字段。

FTA 使用相同公共结构，每个树节点保留 `Rect`、`Results`、`children`、`count`、`faultMode`、`fmeaId`、`fmeaParentId`、`id`、`lamda`、`name`、`parentId`、`rmaSTSLibraryVos`、`selected`、`type`。叶子节点的 `children` 为 `null`。

FTA 的 GET、POST 和批量输入均保留产品及功能，描述按 `text` → `faultMode` → `name` 取第一个非空值，忽略 JSON `null`。命中故障后，局部读取双向因果邻域；命中实体时，以其明确关联的故障为入口。读取深度沿用 `FAULT_QUERY_MAX_DEPTH`，最大 5 跳，默认 3 跳。

在读取范围内，以入口故障可导致的顶层事件为根，沿反向的 `导致/LEADS_TO` 关系展开原因，每条父子连接均对应图谱中的“子事件导致父事件”。多个顶层事件在 `result` 中分别返回树，共享原因在各分支保留，树节点 `id` 在同次响应中唯一，`fmeaId` 标识原图谱事件，`parentId` 和 `fmeaParentId` 对应当前树中的直接父节点。所属实体、功能、措施和属性不会成为虚构的因果父节点；故障现象在存在明确因果关系时可作为事件。

图谱环路按当前路径截断并记录日志；无自然顶层事件的循环分量选择入口事件或稳定的代表作为根。`type` 沿用 `Or`，现有图谱只有因果关系，不能据此推断与门。图谱读取或树展开超过原有节点、关系上限时返回失败，避免悄悄丢失分支。

空批量输入返回空 `result`。未匹配或没有查询文本时保留单节点兜底记录，FTA 的 `selected` 为 `false`；成功匹配的故障入口标为 `true`。FMEA 查询异常继续沿用原兜底协议。FTA 的数据库或树生成异常记录堆栈，返回 HTTP 500，公共结构仍为原来的六个字段，`success: false`、`code: 500`、`result: []`；批量请求任一记录失败时整个请求返回失败，不返回部分成功。

## 排查和验证

FMEA 响应头包含 `X-Fmea-Inference-Engine: unit-system-index-v5`。日志分别记录解析输入、图谱匹配和最终响应：

```text
[FmeaInferenceInput] ... itemCount=1
[FmeaGraphQuery] engine=unit-system-index-v5 ... matchMs=... fieldsMs=...
[FmeaInferenceResponse] status=200 resultCount=... bytes=...
```

`matchMs` 为匹配耗时，`fieldsMs` 为局部字段读取及组装耗时。首次建索引时间包括在匹配时间内。查询异常会记录堆栈；有响应但只有兜底记录时，应结合日志检查数据库连接、索引权限、节点标签和关联数据。

无需访问数据库的服务连通性检查：

```bash
curl -X POST http://127.0.0.1:5001/api/fmea/inference-results -H 'Content-Type: application/json' -d '[]'
curl -X POST http://127.0.0.1:5001/api/fta/inference-results -H 'Content-Type: application/json' -d '[]'
```

项目根目录运行回归检查：

```bash
python -m unittest backend.test_fmea_inference_compatibility
```

测试使用模拟图谱，覆盖输入格式、十字段协议、匹配范围、索引调用、局部字段补全，以及 FTA 多原因分支、共享原因、多个顶层事件、环路、空值、异常响应和实际匹配管线中的分支保留；实际图谱匹配仍需在部署环境验证。
