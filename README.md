**在线体验（GitHub Pages）：<https://zlqd123.github.io/uapi-weather-compare/>**

# UAPI 多城市天气小工具

> 技术选择：Python 3.10+（仅标准库）。假设：当前工作区没有单一项目上下文，所以交付为可独立运行的 Web + CLI 小工具；API 密钥可由网页、环境变量、脚本预留行或配置文件提供。

这个工具接入 UAPI 的「查询天气」接口，支持一次查询多个城市并做对比。直接运行脚本会启动一个只监听本机的 Web UI：在网页里配置 Key、输入城市、查询，并用表格和 SVG 温度混合图查看结果。也保留了命令行与交互式终端模式。默认请求 7 日预报（<code>forecast=true</code>），展示当前天气、最高/最低温度和天气对比。

- 完整 API 地址：<code>https://uapis.cn/api/v1/misc/weather</code>
- 方法：<code>GET</code>
- 鉴权：<code>Authorization: Bearer &lt;KEY&gt;</code>，密钥以 <code>uapi-</code> 开头
- 接口文档：<https://uapis.cn/docs/api-reference/get-misc-weather>

## 文件

| 文件 | 用途 |
| --- | --- |
| [uapi_weather.py](uapi_weather.py) | HTTP 客户端、城市缓存、Web 服务、CLI 入口 |
| [docs/index.html](docs/index.html) | Web UI 页面结构（同时用于本地服务和 GitHub Pages） |
| [docs/styles.css](docs/styles.css) | Web UI 样式（含深色模式与响应式布局） |
| [docs/app.js](docs/app.js) | 网页交互、表格渲染与 SVG 温度混合图 |
| [docs/static-api.js](docs/static-api.js) | GitHub Pages 静态模式的浏览器端 API、Key 与查询缓存适配 |
| [tests/test_uapi_weather.py](tests/test_uapi_weather.py) | 本地 mock HTTP 服务的单元/集成测试 |
| [config.example.json](config.example.json) | 配置文件示例 |
| [LICENSE](LICENSE) | AGPL-3.0-or-later 许可证全文 |

## 配置密钥

### 方式一：网页配置（推荐）

~~~powershell
python uapi_weather.py
~~~

脚本会启动本地 Web UI 并打开浏览器（默认 <code>http://127.0.0.1:8765/</code>）。在页面「1. API Key」中填入 <code>uapi-...</code>：

- 不勾选保存：Key 只存在当前服务进程内，重启后失效。
- 勾选「保存到本机配置文件」：写入 <code>~/.uapi-weather/config.json</code>（Windows 为 <code>C:\Users\&lt;你&gt;\.uapi-weather\config.json</code>）。

页面不会回读或显示已保存的密钥，只会显示「已配置」和来源。GitHub Pages 静态版中，Key 仅存于访问者浏览器（<code>sessionStorage</code>，或勾选记住后的 <code>localStorage</code>）。

### 方式二：环境变量 / 脚本预留行 / 配置文件

脚本顶部预留了一行：

~~~python
RESERVED_API_KEY = ""
~~~

可以直接填写，但不建议把真实密钥提交到版本库。更推荐环境变量：

~~~powershell
$env:UAPI_API_KEY = "uapi-你的密钥"
python uapi_weather.py
~~~

Bash：

~~~bash
export UAPI_API_KEY="uapi-你的密钥"
python uapi_weather.py
~~~

也可以把密钥放进配置文件：

~~~json
{
  "api_key": "uapi-你的密钥"
}
~~~

读取优先级：<code>UAPI_API_KEY</code> &gt; <code>UAPI_KEY</code> &gt; 脚本里的 <code>RESERVED_API_KEY</code> &gt; 配置文件里的 <code>api_key</code>。密钥不会被打印到页面/日志，也不会拼进 URL。

## 用法

~~~powershell
# 默认：启动本地 Web UI（浏览器自动打开）
python uapi_weather.py

# 只启动服务，不打开浏览器；--port 0 表示随机可用端口
python uapi_weather.py --no-browser --port 8765

# CLI：交互式输入城市，逐个核对确认，然后汇总对比
python uapi_weather.py --cli

# CLI：直接指定城市（传了城市时自动走 CLI）
python uapi_weather.py 北京 上海 广州

# CLI：模糊城市名
python uapi_weather.py "北京市" "Tokyo" --lang en

# CLI：直接指定 adcode（6 位数字，或 adcode:110000）
python uapi_weather.py adcode:110000 310000

# CLI：只显示 3 天、扩展字段、终端混合图
python uapi_weather.py 北京 上海 --days 3 --extended --chart

# CLI：额外模块
python uapi_weather.py 北京 --hourly --minutely --indices

# 机器可读输出
python uapi_weather.py 北京 上海 --json
~~~

> 传了城市参数、<code>--json</code>、<code>--interactive</code> 或 <code>--no-interactive</code> 时不会启动 Web，而是走 CLI；需要强制指定时使用 <code>--cli</code>。

## Web UI

启动后打开 <code>http://127.0.0.1:8765/</code>：

- 配置 Key，并选择是否保存到本机配置文件。
- 输入城市名或 adcode；输入框会通过本地 adcode 缓存给出模糊联想。
- 添加/移除多个城市，选择预报天数、语言和可选模块。
- 查询后展示当前天气表、多日对比表、多城温度混合图（SVG）和可展开的详情。
- 「最近查询」缓存最近三次查询：可以一键用缓存里的城市重新查询，也可以直接查看缓存结果。

Web 服务提供以下本地接口：

| 接口 | 用途 |
| --- | --- |
| <code>GET /api/status</code> | 返回是否已配置 Key、来源和路径；不返回密钥 |
| <code>GET /api/cities?q=北京</code> | 本地城市模糊匹配候选 |
| <code>GET /api/history</code> | 最近三次查询的摘要（城市、选项、成功/失败数） |
| <code>GET /api/history/{id}</code> | 某次查询的完整缓存结果 |
| <code>POST /api/config</code> | 提交 <code>{"api_key": "uapi-...", "save": false}</code> |
| <code>POST /api/weather</code> | 提交城市、选项并查询；同时写入查询历史 |

默认绑定 <code>127.0.0.1</code>，不会对局域网开放。若改成 <code>--host 0.0.0.0</code>，页面和 Key 配置也会暴露给能访问该端口的人，应自行加网络层访问控制。

## GitHub Pages 静态版

在线地址：<https://zlqd123.github.io/uapi-weather-compare/>

<code>docs/</code> 同时是 GitHub Pages 的发布目录（<code>main</code> 分支的 <code>/docs</code>，含 <code>.nojekyll</code>）。打开 Pages 时没有后端服务，<code>static-api.js</code> 会在浏览器内模拟本地 Web API：

- **Key**：每个访问者自行填写。默认放 <code>sessionStorage</code>（仅当前标签页）；勾选「记住 Key」后放 <code>localStorage</code>。
- **查询历史**：最多 3 条，放 <code>localStorage</code>。
- **城市 adcode 缓存**：放 <code>localStorage</code>。
- 所有内容只存在访问者自己的浏览器里，遵循浏览器的同源存储、过期/清理、隐私模式与容量限制；清除站点数据后即丢失。页面提供「清除此浏览器中的 Key 与查询缓存」按钮。
- 浏览器把 Key 放在 <code>Authorization: Bearer ...</code> 请求头中，直接请求 <code>https://uapis.cn/api/v1/misc/weather</code>，不经过 GitHub Pages 服务器。
- 页面需要能完成跨域请求。UAPI 对 GitHub Pages 来源返回了 CORS 头；若网络、代理、扩展或隐私设置阻止跨域请求，页面会显示对应错误。

本地运行 <code>python uapi_weather.py</code> 时仍由 Python 服务处理 Key 与历史；两种模式共用 <code>docs/</code> 下的页面、样式和交互代码。

## CLI 交互式流程

~~~powershell
python uapi_weather.py --cli
~~~

1. 输入城市名或 6 位 adcode，多个用逗号分隔。
2. 工具逐个显示解析结果（本地 adcode 命中、无匹配或有歧义），逐个确认 <code>y/n/r</code>。
3. 确认完后汇总待查询城市，再确认是否开始。
4. 查询结束后输出当前对比表、多日对比表和终端温度混合图。

### 参数

| 参数 | 说明 |
| --- | --- |
| <code>CITY</code> | 城市名，支持中文和英文，例如 <code>北京</code>、<code>Tokyo</code> |
| <code>ADCODE</code> | 6 位行政区编码，例如 <code>110000</code>；也接受 <code>adcode:110000</code> |
| <code>--lang zh\|en</code> | 返回语言，默认 <code>zh</code> |
| <code>--current-only</code> | 不请求多日预报 |
| <code>--days 1-7</code> | 本地最多展示几天，默认 7；接口本身没有 <code>days</code> 参数 |
| <code>--extended</code> | 请求体感温度、能见度、气压、紫外线、AQI 等扩展字段 |
| <code>--hourly</code> | 请求并展示逐小时预报 |
| <code>--minutely</code> | 请求并展示分钟级降水 |
| <code>--indices</code> | 请求并展示 18 项生活指数 |
| <code>--json</code> | 输出 JSON，包含每个城市的成功结果或结构化错误 |
| <code>--cli</code> | 使用命令行模式；不带参数时默认启动 Web |
| <code>--interactive</code> | 强制 CLI 交互式选城 |
| <code>--no-interactive</code> | 禁用交互式；无城市时按 IP 定位 |
| <code>--chart / --no-chart</code> | 是否输出终端多城温度混合图；交互模式默认输出 |
| <code>--host</code> | Web 监听地址，默认 <code>127.0.0.1</code> |
| <code>--port</code> | Web 端口，默认 <code>8765</code>；<code>0</code> 为随机端口 |
| <code>--no-browser</code> | 启动 Web 后不自动打开浏览器 |
| <code>--timeout</code> | 单次请求超时秒数，默认 20 |
| <code>--retries</code> | 429/5xx/网络错误的重试次数，默认 2 |
| <code>--workers</code> | 多城市并发数，默认 4 |
| <code>--cache-file</code> | 自定义城市 adcode 缓存路径（查询历史放在同目录） |
| <code>--no-cache</code> | 禁用本地城市缓存 |
| <code>--config</code> | 自定义配置文件路径 |
| <code>--verbose</code> | 在 stderr 显示本地匹配/回退细节 |

## 多城天气混合绘图：方案分析

目标是同一时间轴上比较多座城市，并混合展示「最高温、最低温」以及可选的降水/空气质量信息，而不是把不同单位的指标硬塞进同一条 Y 轴。

当前已实现两种轻量方案：

- Web：内联 SVG 折线图。每座城市一种颜色，实线为最高温，虚线为最低温，点带原生 tooltip；共享温度刻度和日期轴。无需 CDN 或第三方库。
- CLI：<code>--chart</code> 的 Unicode 温度区间图。每座城市一个符号，竖线/端点表示当日最高到最低温，共享刻度，适合在终端快速核对。

| 方案 | 优点 | 限制 | 适用场景 |
| --- | --- | --- | --- |
| 终端 Unicode 图（已实现） | 零依赖、即时、可离线 | 分辨率和交互有限，城市多时会拥挤 | CLI 快速对比、远程终端 |
| HTML + 内联 SVG（已实现） | 零依赖、清晰、响应式、可加 tooltip/图例 | 需要浏览器，复杂交互要手写 | 本地 Web UI、报告 |
| HTML + 图表库（ECharts/Chart.js） | 交互和动画丰富，开发快 | 需要 CDN/打包依赖，离线与 CSP 更复杂 | 有前端工程的项目 |
| matplotlib 导出 PNG | 出版级静态图，格式控制强 | 额外依赖，中文字体需配置 | 报告、截图、邮件 |
| Rich/Textual TUI | 终端内交互体验好 | 依赖和状态管理更复杂 | 重度终端用户 |

推荐路线：

1. 先保留当前「终端区间图 + Web SVG」，满足零依赖和即时查看。
2. 若需要更丰富的混合图，优先扩展 Web SVG：温度线放主面板，降水做下方独立小面板，AQI 用色带或卡片，不引入双 Y 轴。
3. 只有确实需要导出图片时再加 matplotlib，并显式配置 CJK 字体。
4. 数据层已经统一为城市 + 日期 + 温度/天气，后续图表后端可以复用，不必重复解析接口。

混合图的几个约束：最高/最低温共用 °C 轴；降水单位是 mm，应单独面板；AQI 是 0-500 的无量纲指数，适合颜色而非温度轴；缺日期时断线而不是补 0；颜色之外同时用实线/虚线和点形状区分，避免只依赖颜色。

## 城市模糊查询与 adcode 缓存

1. 先对本地缓存做规范化匹配：精确、包含、以及 <code>difflib</code> 相似度。
2. 唯一命中时，直接用缓存里的 <code>adcode</code> 请求接口。
3. 没有命中、或候选有歧义时，把原始城市名作为 <code>city</code> 参数交给接口。
4. 请求成功后，把接口返回的 <code>adcode</code>、城市、区县和本次查询名写回缓存，下一次即可本地命中。
5. 如果本地 <code>adcode</code> 已失效（接口返回 404），会自动回退为城市名再查一次。

默认缓存位置是 <code>~/.uapi-weather/cities.json</code>。缓存只是一个 JSON 文件，可以删除、手工整理，或用 <code>--cache-file</code> 指到项目内。初始只预置了文档里出现的北京 <code>110000</code>；其他映射来自真实接口返回，不凭空编造。

城市显示与匹配的补充规则：

- 结果标题保留用户查询词（例如「前进农场」），行政区划（省/市/区县）和 adcode 单独展示，不再把查询词折叠成上级城市名。
- 例如接口返回「前进农场」为黑龙江省 / 佳木斯市 / 同江市、adcode <code>230881</code>；「佳木斯市」为黑龙江省 / 佳木斯市、adcode <code>230800</code>，两者会明确区分。
- 有区县时，本地 adcode 匹配优先使用区县和显式别名，不把上级城市名当作该条目的别名，避免下级条目抢走上级城市的匹配。

## 最近查询缓存

Web 端每次完成查询后，会把本次查询写入 <code>history.json</code>：

- 只保留最近 3 条；相同城市、天数、选项的重复查询会更新旧记录而不是重复占位。
- 每条包含查询城市、选项、天数、每个城市的完整结果和汇总文本。
- 不包含 API Key。
- 本地服务默认位置是 <code>~/.uapi-weather/history.json</code>；使用 <code>--cache-file</code> 时，历史文件放在同一个目录。
- GitHub Pages 静态版不写服务器文件：历史保存在访问者浏览器的 <code>localStorage</code>，仍最多 3 条。
- 页面上的「用这些城市重新查询」会恢复城市和选项并发起新请求；「查看缓存结果」只读取缓存，不发起网络请求。

## 错误与边界处理

- 参数校验：城市名长度/控制字符、<code>adcode</code> 必须为 6 位数字、<code>lang</code> 只能 <code>zh</code>/<code>en</code>、<code>--days</code> 1-7、超时/重试/并发范围。
- 超时和网络异常：捕获 <code>URLError</code>、<code>TimeoutError</code>、连接错误，有限重试后返回清晰错误。
- 非 2xx：解析文档中的 <code>{"code", "message"}</code>，保留 HTTP 状态码和业务错误码。
- 文档列出的错误：<code>400 INVALID_PARAMETER</code>、<code>404 NOT_FOUND</code>、<code>500 INTERNAL_SERVER_ERROR</code>、<code>503 SERVICE_UNAVAILABLE</code>。
- 限流：对 HTTP <code>429</code> 做有限重试，并尊重 <code>Retry-After</code>（秒数或 HTTP 日期）。文档没有给出具体的限流头或限流错误码，所以这里按标准 HTTP 语义处理，不臆造字段。
- 成功响应但 JSON 非法/顶层不是对象：抛出协议错误，不把脏数据当天气结果。
- 多城市查询：单个城市失败不会拖垮整批；其余城市仍会输出。
- Web API：请求体必须是 JSON；非法 Key、非法选项、非法天数、未配置 Key 都返回 400 和结构化 <code>{"error": {"code", "message"}}</code>，不会回传 Key。Web 模式下不会因为某个城市失败而退出服务。

CLI 退出码：

| 退出码 | 含义 |
| --- | --- |
| <code>0</code> | 全部查询成功 |
| <code>1</code> | 配置/参数错误 |
| <code>2</code> | 部分成功、部分失败 |
| <code>3</code> | 全部查询失败 |

## 字段说明与文档边界

- <code>weather</code> 是天气现象文本，不是固定枚举；需要稳定分类时可参考文档的天气图标代码，但本工具只展示接口实际返回的 <code>weather_icon</code>/<code>weather</code>，不假设存在未在响应示例中列出的字段。
- 文档正文提到 <code>weather_code</code>，但响应字段示例里列出的是 <code>weather_icon</code>。本工具按响应示例处理，不凭记忆补一个 <code>weather_code</code>。
- 响应字段并未全部标记为必返回；缺失时显示「未返回」或 <code>-</code>，而不是伪造默认天气。
- 文档没有提供 <code>days</code> 查询参数，因此 <code>--days</code> 只控制本地展示，不会发送给接口。

## 测试

不需要密钥或网络，测试会启动本地 mock UAPI HTTP 服务和本地 Web 服务：

~~~powershell
$env:PYTHONIOENCODING = "utf-8"
python -m unittest discover -s tests -v
~~~

当前共 44 个测试，覆盖：HTTP 状态码、鉴权头、查询参数、429/5xx 重试、错误体解析、本地模糊匹配、交互式确认、终端混合图、最近三次查询缓存，以及 Web 静态页面、Key 配置接口、城市联想、历史列表/详情和查询接口。

自动化验证使用本地 mock UAPI 服务，没有使用真实 Key 调用线上天气接口；真实天气数据仍需要你在网页或环境变量中配置有效 Key 后验证。Web 服务本身已在本地启动，并通过 HTTP 和无头浏览器冒烟测试（页面/JS/CSS/status/history 均正常渲染）。

## 最小接入代码

如果只需要在自己的 Python 项目里调用接口，可以只复用客户端部分：

~~~python
from uapi_weather import UapiWeatherClient, WeatherOptions

client = UapiWeatherClient("uapi-你的密钥")
data = client.fetch(
    city="北京",
    options=WeatherOptions(forecast=True, extended=True),
)
print(data["city"], data["weather"], data["temperature"])
~~~

实际项目中建议像 CLI 一样从环境变量/配置读取密钥，不要把 <code>uapi-...</code> 写进源码。

## 许可证

本项目以 **GNU Affero General Public License v3.0 or later（AGPL-3.0-or-later）** 发布，完整条款见 [LICENSE](LICENSE)。

AGPL 对网络服务有额外要求：如果把修改后的版本作为网络服务提供给用户，需要按许可证提供对应的源代码。
