# OmniDoc Pro

**一站式本地文档预处理工作台，为 RAG（检索增强生成）而设计。**

作者：[Leopold](https://leopold.loc.cc/) · [PyPI](https://pypi.org/project/omnidoc-pro/) · [下载 exe](https://github.com/leop017/omnidoc-pro/releases) · [更新日志](./RELEASE_NOTES/README.md)

将 Word / Excel / PDF / PPT / 图片 / 音频 / HTML / CSV / 网页等 15+ 格式统一转换为 RAG 友好的 Markdown 或分块（chunks），支持可选 LLM 图像描述增强。默认在本地运行，只有三种情况会联网：转换网页 URL；转换音频（上传到 Google 语音识别）；启用 LLM 增强并配置远程 API（指向本地 Ollama 则不出本机）。

> **MarkItDown 是格式转换器，OmniDoc Pro 是 RAG 管道。** 它复用了 MarkItDown 的格式覆盖，在此基础上增加三级优雅降级（深度 → 广度 → LLM）、结构化分块（带元数据与偏移量）、内置 LLM 图像增强、SSRF 防护。如果你只需要"PDF 转 Markdown"，直接用 MarkItDown；如果你需要生产级 RAG 预处理管道，用 OmniDoc Pro。

<p>
  <a href="https://pypi.org/project/omnidoc-pro/"><img alt="PyPI 版本" src="https://img.shields.io/pypi/v/omnidoc-pro?label=PyPI&color=blueviolet"></a>
  <img alt="Python 版本" src="https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blueviolet">
  <img alt="测试" src="https://img.shields.io/badge/tests-1240%20passed-rgb:4c1,1f6,1d4">
  <a href="./LICENSE"><img alt="许可" src="https://img.shields.io/badge/license-GPL%20v3%20%7C%20Commercial-rgb:4c1,1f6,1d4"></a>
</p>
<p>
  <a href="https://github.com/leop017/omnidoc-pro/stargazers"><img alt="GitHub Stars" src="https://img.shields.io/github/stars/leop017/omnidoc-pro?style=flat-square"></a>
  <a href="https://github.com/leop017/omnidoc-pro/issues"><img alt="GitHub Issues" src="https://img.shields.io/github/issues/leop017/omnidoc-pro?style=flat-square"></a>
  <a href="https://github.com/leop017/omnidoc-pro/commits/main"><img alt="GitHub Last Commit" src="https://img.shields.io/github/last-commit/leop017/omnidoc-pro?style=flat-square"></a>
</p>

[核心特性](#-核心特性) · [跑分](#-跑分) · [快速开始](#-快速开始) · [支持格式](#-支持格式) · [Python API](#python-api) · [许可证](#-许可证)

## ✨ 核心特性

| 特性 | 说明 |
|------|------|
| **深度解析** | Word（`.docx`）/ Excel（`.xlsx`）深度解析：Word 输出 Markdown 表格（首行作表头），合并单元格的文本填到它覆盖的每一格，每行单独切块也不丢分组（数字只留在首格，避免求和重复计算，可用 `--merge-fill` 调整）；Excel 数字按原值输出（CLI `--excel-zero-pad` 或 WebUI 开关可让 `000000` 这类纯零格式按显示值补零，保留款号/物料号前导零），没有 `NaN` / `Unnamed` 填充 |
| **广度覆盖** | PDF / PPT / 图片 / 音频 / HTML / CSV / EPUB / 网页 URL 等 15+ 格式（MarkItDown 引擎） |
| **优雅降级** | 深度引擎失败自动降级到广度引擎，单个文件出错不中断整批处理 |
| **RAG 分块** | 内置 4 种分块策略（固定大小 / 句子 / Markdown 结构 / 按 token），输出带元数据 |
| **LLM 增强** | 可选 OpenAI / Ollama 图像描述，`asyncio.Semaphore` 限流，`--offline` 时跳过（只关闭 LLM，网页抓取与音频转写仍会联网） |
| **扫描版 PDF** | 可选：用视觉模型逐字转写没有文字层的 PDF 页，混合 PDF 只补扫描页（默认关闭，需 `[vision]`） |
| **SSRF 防护** | URL 抓取自动拒绝内网 / 回环 / 保留 IP，防止服务器端请求伪造 |
| **UI 解耦** | 核心层零 UI 依赖；Gradio WebUI 和 Typer CLI 只是薄壳 |

## 📈 跑分

在公开基准 [OfficeDocBench v2.1](https://www.sunholo.com/ailang-parse/benchmarks.html)（87 个文件、11 种格式，答案取自源文件的 Office XML）上，用官方评分脚本本地运行（2026-12-21）：

| 解析器 | 综合 | 计入不支持 | DOCX | XLSX | PPTX |
|---|---|---|---|---|---|
| Pandoc 3.14 | 81.0 | 73.5 | 79.1 | 84.4 | 69.1 |
| Docling 2.152.0 | 73.4 | 70.9 | 70.1 | 85.3 | 68.9 |
| **OmniDoc Pro 0.6.0** | **70.3** | **59.0** | **58.3** | **83.7** | 72.8 |
| MarkItDown 0.1.5 | 68.4 | 57.4 | 54.6 | 82.3 | 72.8 |

- **综合**为能解析的文件上的平均分，**计入不支持**把不支持或失败的文件按 0 分计。OmniDoc 不支持 OpenDocument（`.odt` / `.ods` / `.odp`，共 12 个文件），这是「计入不支持」低于 Docling 的主要原因。
- Word、Excel 由 OmniDoc 深度引擎处理，DOCX、XLSX 均高于 MarkItDown；PPTX 等其他格式由 MarkItDown 引擎处理，分数与之相同。
- 其他解析器的成绩取自官方公布结果；本地重跑 MarkItDown 与公布成绩逐文件一致。接入代码、失分明细和复现步骤见 [benchmarks/officedocbench](./benchmarks/officedocbench/README.md)。

## 📦 架构

```
┌─────────────────────────────────────────────────────┐
│  UI 层（薄壳，零核心逻辑）                           │
│  Gradio WebUI (omnidoc.ui.webui)                   │
│  Typer CLI    (omnidoc.ui.cli)                     │
├─────────────────────────────────────────────────────┤
│  控制器层（纯核心，唯一入口）                        │
│  ConversionController                               │
│    ├── EngineRouter（广度+深度路由 / 降级链）        │
│    └── ProcessingPipeline（清洗→分块→LLM 增强）     │
├─────────────────────────────────────────────────────┤
│  引擎层                                             │
│  DeepEngine (.doc/.docx/.xls/.xlsx 深度解析)        │
│  MarkItDownEngine (PDF/PPT/图片/URL 等广度解析)      │
├─────────────────────────────────────────────────────┤
│  处理器层                                            │
│  WordMdCleaner (页码/空行/重复行/空格 清洗)          │
│  FixedSize / Sentence / Markdown / Token Chunker    │
│  LlmEnhancer (图像描述, asyncio.Semaphore 限流)     │
├─────────────────────────────────────────────────────┤
│  核心模型                                           │
│  OmniDocConfig (Pydantic)                           │
│  Document / Chunk / Element / DocumentResult         │
│  EngineInterface / CleanerInterface / ...           │
└─────────────────────────────────────────────────────┘
```

## 🚀 快速开始

### 无 Python 环境？直接下 exe（Windows）

Windows 用户可下载独立可执行文件（已内置 Python + 全部依赖，解压即用）：

- [`omnidoc.exe`](https://github.com/leop017/omnidoc-pro/releases) — CLI 版（把文件拖到 exe 上即可转换，结果显示在窗口中；双击查看用法）
- [`omnidoc-web.exe`](https://github.com/leop017/omnidoc-pro/releases) — WebUI 版（自动开浏览器）

> 注：exe 中 token 分块（tiktoken）首次使用需联网下载编码文件，之后会缓存；离线环境请改用其他分块策略。

Linux / macOS 用户请通过 `pip install` 安装。

### 安装

```bash
# 推荐：全功能（深度 + 广度 + LLM + CLI + WebUI + 测试）
pip install "omnidoc-pro[full]"

# 仅核心 + 深度引擎（Word/Excel）
pip install omnidoc-pro

# 按需安装
pip install "omnidoc-pro[markitdown]"   # 广度引擎核心（PDF/PPTX/HTML/CSV/图片等）
pip install "omnidoc-pro[markitdown-all]"  # 广度引擎全量（含 PDF/PPTX/.msg/音频/YouTube 全部可选解析器）
pip install "omnidoc-pro[llm]"          # LLM 图像描述
pip install "omnidoc-pro[vision]"       # 扫描版 PDF 视觉转写（pypdfium2，配合 [llm]）
pip install "omnidoc-pro[cli]"         # Typer 命令行
pip install "omnidoc-pro[gui]"         # Gradio WebUI
```

> `[full]` 安装已自动包含 MarkItDown **全量**依赖（`markitdown[all]`），覆盖 PDF/PPTX/.msg/音频/YouTube 等全部广度格式；基础安装的核心依赖已自带 Word/Excel/图片解析，仅缺上述广度格式。仅安装基础包时广度引擎不可用（深度引擎正常），安装 `[markitdown-all]` 可启用完整广度。

> 🔒 **WebUI 安全提示**：Gradio 6.33.0 及更早版本依赖的 orjson 存在未修复漏洞（[CVE-2026-111186](https://nvd.nist.gov/vuln/detail/cve-2026-111186) 等），Gradio 6.33.1 起已改用修复版 meteorjson。之前装过 `[gui]` / `[full]` 的用户请执行 `pip install -U "gradio>=6.33.1"`；新安装默认即为新版。Windows exe（v0.5.3 起）内置的 Gradio 已是修复版，不受影响。

### 30 秒上手

```bash
pip install "omnidoc-pro[full]"
omnidoc convert report.docx -f md          # 转换 Word → Markdown
omnidoc convert data.xlsx -f md --chunk    # 转换 Excel → 分块
```

### 命令行使用

```bash
# 转换单个文件
omnidoc convert report.docx -f md

# 批量转换 + RAG 分块
omnidoc convert docs/*.pdf docs/*.docx --chunk --chunk-strategy sentence --chunk-size 512
omnidoc convert docs/*.md --chunk --chunk-strategy token --chunk-size 512   # 按 token 计数（需 pip install "omnidoc-pro[tokens]"）

# 启用 LLM 图像描述
omnidoc convert slides.pptx --llm --llm-base-url http://localhost:11434/v1 \
    --llm-api-key sk-xxx --llm-model llama3 --json

# 扫描版 PDF：用视觉模型转写没有文字层的页（模型需支持图片输入）
omnidoc convert scanned.pdf --llm --pdf-vision --llm-base-url http://localhost:11434/v1 \
    --llm-provider ollama --llm-model qwen2.5vl

# JSON 输出（适合 RAG 管线集成）
omnidoc convert data.xlsx --json

# 离线模式：不调用任何 LLM（网页抓取与音频转写仍会联网）
omnidoc convert slides.pptx --offline

# 指定文本文件编码（.csv/.txt/.md/.html 等；很短的 GBK 文件自动识别可能出错）
omnidoc convert 名单.csv --encoding gbk

# 关闭默认清洗：发票、对账单等需要逐行保留的文件
omnidoc convert invoice.pdf --no-clean

# Excel 合并单元格的值填到每一格（Word 默认已如此）
omnidoc convert report.xlsx --enhanced-md

# 合并单元格填充：text 只填文本、数字留在首格（默认）；all 全部填入；none 留空
omnidoc convert report.xlsx --enhanced-md --merge-fill none

# Excel：纯零数字格式（如 000000）按显示值补零，保留款号/物料号前导零
omnidoc convert 款号.xlsx --excel-zero-pad

# Word 使用 0.6.0 之前的旧版输出（表格拆成逐格段落）
omnidoc convert report.docx --word-legacy-md
```

`convert` 的退出码：`0` 至少一个来源成功，`1` 全部失败，`2` 参数错误。批量转换时若需要“有任何一个失败就让脚本报错”，加 `--strict`，此时部分失败返回 `3`。`-f` 只接受 `md` / `html` / `json`（不区分大小写），其他值直接报错退出。指定 `--encoding` 后，按该编码解码失败会报错，不会退回自动识别；该参数对 PDF、Office 等二进制文件和网页 URL 不生效。WebUI 的「文本文件编码」与库里的 `cfg.markitdown.charset` 是同一个设置。

### WebUI 使用

```bash
omnidoc webui --port 7860
# 浏览器自动打开 http://127.0.0.1:7860
```

<details>
<summary>开了系统代理（Windows）启动报 502？</summary>

启动 WebUI 时，OmniDoc 会先把系统代理设置导出为 `HTTP_PROXY` / `HTTPS_PROXY`，再把 `localhost,127.0.0.1,::1` 加进 `NO_PROXY` / `no_proxy`。这样本机地址不走代理，Gradio 启动不会报 502，LLM 请求仍然走系统代理。你自己设置过的代理环境变量（不分大小写）会原样保留，以你的为准；`NO_PROXY` 里已有的条目也会保留。其他系统上，只在设置了代理环境变量时才补充 `NO_PROXY`。加了 `--share` 时不导出系统代理：Gradio 的分享隧道（frpc 子进程）会继承这些环境变量并改走代理，socks 代理或只放行 443 的公司代理下会连不上；这时 frpc 和以前一样直连，LLM 请求照常读取系统代理（`--share` 模式下 Gradio 不会因为本机地址 502 而中止启动）。

</details>

### Python API

```python
from omnidoc import get_controller, OmniDocConfig

cfg = OmniDocConfig()
cfg.chunking.enabled = True
cfg.chunking.strategy = "markdown"
cfg.chunking.chunk_size = 256
cfg.chunking.chunk_overlap = 32

controller = get_controller()
result = controller.convert("report.docx", cfg)

print(result.markdown)        # RAG 友好的 Markdown
print(len(result.chunks))     # 分块数量
for chunk in result.chunks:
    print(chunk.text[:100])
```

### 输出示例

`sales_2025.xlsx` 含两个工作表：「销售汇总」（部门 / 金额 / 状态，3 行）和「明细」（客户 / 订单号 / 金额 / 备注，2 行）。`omnidoc convert sales_2025.xlsx -f md` 输出的 Markdown（终端里正文前还有一行文件名和一行 `引擎=… · 状态=… · 耗时=…`）：

````markdown
<!-- source: sales_2025.xlsx | sheet: 销售汇总 | rows: 3 | cols: 3 -->

| 部门 | 金额 | 状态 |
| --- | --- | --- |
| 华东 | 1234 | 已审核 |
| 华南 | 5678 | 待审批 |
| 华北 | 3210 | 已审核 |

<!-- source: sales_2025.xlsx | sheet: 明细 | rows: 2 | cols: 4 -->

| 客户 | 订单号 | 金额 | 备注 |
| --- | --- | --- | --- |
| 张三 | ORD-2025-001 | 200 | 首单 |
| 李四 | ORD-2025-002 | 450 | VIP |
````

每个工作表前有一行 `<!-- source | sheet | rows | cols -->` 注释，单元格按原值输出（不套用 Excel 的数字格式）。

`omnidoc convert sales_2025.xlsx --chunk --chunk-strategy markdown --json` 的输出（`elapsed` 每次不同）：

```json
[
  {
    "source": "sales_2025.xlsx",
    "source_format": "xlsx",
    "engine": "deep",
    "status": "ok",
    "fallback_used": false,
    "success": true,
    "chunk_count": 1,
    "metadata": {
      "source": "sales_2025.xlsx",
      "format": "xlsx",
      "sheet_count": 2,
      "skipped": [],
      "sheets": [
        {
          "sheet": "销售汇总",
          "rows": 3,
          "cols": 3
        },
        {
          "sheet": "明细",
          "rows": 2,
          "cols": 4
        }
      ]
    },
    "output_paths": [],
    "warnings": [],
    "errors": [],
    "elapsed": 0.43,
    "markdown": "<!-- source: sales_2025.xlsx | sheet: 销售汇总 | rows: 3 | cols: 3 -->\n\n| 部门 | 金额 | 状态 |\n| --- | --- | --- |\n| 华东 | 1234 | 已审核 |\n| 华南 | 5678 | 待审批 |\n| 华北 | 3210 | 已审核 |\n\n<!-- source: sales_2025.xlsx | sheet: 明细 | rows: 2 | cols: 4 -->\n\n| 客户 | 订单号 | 金额 | 备注 |\n| --- | --- | --- | --- |\n| 张三 | ORD-2025-001 | 200 | 首单 |\n| 李四 | ORD-2025-002 | 450 | VIP |",
    "chunks": [
      {
        "text": "<!-- source: sales_2025.xlsx | sheet: 销售汇总 | rows: 3 | cols: 3 -->\n\n| 部门 | 金额 | 状态 |\n| --- | --- | --- |\n| 华东 | 1234 | 已审核 |\n| 华南 | 5678 | 待审批 |\n| 华北 | 3210 | 已审核 |\n\n<!-- source: sales_2025.xlsx | sheet: 明细 | rows: 2 | cols: 4 -->\n\n| 客户 | 订单号 | 金额 | 备注 |\n| --- | --- | --- | --- |\n| 张三 | ORD-2025-001 | 200 | 首单 |\n| 李四 | ORD-2025-002 | 450 | VIP |",
        "metadata": {
          "header": "",
          "chunk_index": 0,
          "chunk_count": 1
        },
        "start_index": 0,
        "end_index": 347
      }
    ]
  }
]
```

`--json` 输出一个数组，每个来源一项。来源信息（`source` / `engine` / `status`、各工作表的行列数等）在每项顶层和 `metadata` 里；每个 chunk 带 `text`、`start_index` / `end_index`（在 `markdown` 中的字符区间）和 `metadata`（`header` 所在标题、`chunk_index` / `chunk_count`），写入向量数据库时可把来源信息合并进 chunk 的 metadata。这个文件很小，默认 `--chunk-size` 下只分出 1 块。

## 📋 支持格式

| 类别 | 格式 | 引擎 |
|------|------|------|
| 深度 | `.docx` `.doc` `.xls` `.xlsx` | DeepEngine（python-docx / openpyxl / pandas） |
| 广度 | PDF `.pdf` | MarkItDownEngine |
| 广度 | PPT `.pptx` | MarkItDownEngine |
| 广度 | 图片 `.png` `.jpg` `.jpeg` | MarkItDownEngine |
| 广度 | 音频 `.mp3` `.wav` `.m4a` | MarkItDownEngine（需 `[markitdown-all]`；mp3 / m4a 另需 ffmpeg。转写会把音频上传到 Google 语音识别服务，默认按英语识别） |
| 广度 | 网页 `http(s)://...` | MarkItDownEngine（SSRF 防护；页面解压后超过 100 MB 即停止抓取） |
| 广度 | HTML `.html` `.htm` | MarkItDownEngine |
| 广度 | CSV `.csv` | MarkItDownEngine |
| 广度 | EPUB `.epub` | MarkItDownEngine |
| 广度 | 文本 `.txt` `.md` | MarkItDownEngine |

**清洗范围**：默认清洗（去页码、合并空行、删连续重复行、规整空格）只用于 Word / PDF / PPT / EPUB / HTML / 网页 / Excel / CSV / Markdown / reST 的转换结果。`.txt` `.tsv` `.json` `.jsonl` `.log` `.xml` `.yaml` `.sql` 及代码等纯文本、数据文件原样输出，不做清洗（Tab、重复记录、连续空格都是数据）。

⚠️ 默认清洗会删除**连续相同的行**（例如两行都是 `100.00`；表格行和列表项除外）和**单独一行的 `[2]`、`- 5 -`、`第 3 页`、`Page 3`**，且不会给出警告。处理发票、对账单、报价单等文件时，请加 `--no-clean`（WebUI 勾选「关闭默认清洗」，Python API 设置 `cfg.cleaning.enabled = False`）。

**资源上限（MarkItDown ≥ 0.1.10）**：广度引擎沿用 MarkItDown 自带的默认上限，用来挡住超大文件和压缩炸弹。

| 类别 | 默认上限 | 配置项 |
|------|----------|--------|
| PDF | 输入 128 MB；单页 10 万字符；全文 200 万字符 | `markitdown.pdf_limits` |
| 压缩包（`.zip`，以及经 MarkItDown 处理的 `.docx` / `.epub`） | 单成员 32 MB；解压总量 128 MB；最多 10000 项；嵌套 16 层；压缩比 100 倍 | `markitdown.archive_limits` |

超出上限时，转换以中文错误结束，说明超了哪一项，不会再交给其他引擎。确认文件可信后，可以只调高需要的那一项，其余保持默认（键名与 MarkItDown 的 `PdfLimits` / `ArchiveLimits` 字段一致）：

```python
cfg = OmniDocConfig()
cfg.markitdown.pdf_limits = {"max_input_bytes": 512 * 1024 * 1024}   # PDF 放宽到 512 MB
cfg.markitdown.archive_limits = {"max_compression_ratio": 1000}       # 压缩比放宽到 1000 倍
print(cfg.markitdown.validate_issues())  # [] 表示配置合法；键名或取值有误时返回中文说明
result = get_controller().convert("big.pdf", cfg)
```

## 🗂 项目结构

```
omnidoc/
├── core/         # OmniDocConfig / Document / Chunk / 接口
├── engines/      # DeepEngine（深度）+ MarkItDownEngine（广度 + SSRF 防护）
├── controller/   # EngineRouter（路由/降级链）+ ConversionController（唯一入口）
├── processors/   # 清洗 + 4 种分块器 + LlmEnhancer
├── ai/           # LLM 服务（连接探测 / 图像描述 / 限流）
└── ui/           # CLI（Typer）+ WebUI（Gradio）薄壳
```

## 🔒 许可证

双许可模式：

| 使用场景 | 许可证 | 说明 |
|---------|--------|------|
| 个人 / 开源 / 学术 | **GPL v3**（免费） | 衍生作品必须以 GPL v3 发布 |
| 企业 / 商业闭源 | **商业授权**（付费） | 免除 GPL v3 开源义务 |

- [GPL v3 全文](./LICENSE) | [商业许可条款](./LICENSE-COMMERCIAL.md) | 商业授权咨询：leop@astermail.org

## 🤝 贡献

欢迎参与！请参阅 [CONTRIBUTING.md](./CONTRIBUTING.md)。

### 开发环境

```bash
# 克隆仓库
git clone https://github.com/leop017/omnidoc-pro.git
cd omnidoc-pro

# 创建虚拟环境
python -m venv .venv
.venv\Scripts\activate        # Windows（二选一）
source .venv/bin/activate     # Linux/macOS（二选一）

# 安装开发依赖
pip install -e ".[full,test]"

# 运行测试
pytest tests/ -v

# 代码检查
ruff check .
```

## 📦 发布（Releases）

<details>
<summary>维护者发布流程（点击展开）</summary>

### 自动发布（推荐）

推送 `vX.Y.Z` tag 即自动触发两套 GitHub Actions，无需手动运行任何脚本：

- [`.github/workflows/release.yml`](./.github/workflows/release.yml)
  触发：`push` 到 `v*.*.*` tag（也可在 Actions 页面手动 **Run workflow**，指定 tag）
  流程：
  - Linux（`build`）：构建 sdist + wheel
  - Windows（`build-exe`）：用 PyInstaller 打包 `omnidoc.exe`（CLI）与 `omnidoc-web.exe`（WebUI）
  - `release`：创建 GitHub Release，把以上 4 个文件一并附上（自动带 `RELEASE_NOTES/X.Y.Z.md` 作为 release notes）
  所需 secret：`GITHUB_TOKEN`（内置，无需配置）

- [`.github/workflows/publish-pypi.yml`](./.github/workflows/publish-pypi.yml)
  触发：`push` 到 `v*.*.*` tag（也可在 Actions 页面手动 **Run workflow**，指定 tag）
  流程：build → `twine upload` 到正式 PyPI
  所需 secret：`PYPI_API_TOKEN`（以 `pypi-` 开头的 API token，单一 token，用户名固定为 `__token__`）

> **手动 Run workflow 说明**：两个 workflow 都支持在 GitHub Actions 页面点 **Run workflow**，输入参数 `ref` 要填一个**已存在的 tag**（如 `v0.1.1`），workflow 会 checkout 该 tag 并构建上传。

典型发布流程：

```bash
# 1. bump pyproject.toml 与 omnidoc/__init__.py 的 version 字段（两者保持一致）
# 2. 写 RELEASE_NOTES/x.y.z.md
# 3. 打 tag 并推送（同时触发两个 workflow）
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin vX.Y.Z
# 到 GitHub Actions 页面查看两个 workflow 的运行状态
```

> 仅维护者：本地可借助 `scripts/release.py` 一键完成 build / tag / 手动 PyPI 上传，详见该脚本头部说明。

</details>

## 📊 版本

当前版本 **0.8.0** — 完整变更日志见 [RELEASE_NOTES/](./RELEASE_NOTES/README.md)

## 🙏 致谢

- [MarkItDown](https://github.com/microsoft/markitdown) — 广度解析引擎
- [Mammoth](https://github.com/mwilliamson/python-mammoth) — Word 转 HTML
- [python-docx](https://python-docx.readthedocs.io/) — Word 结构化解析
- [Gradio](https://www.gradio.app/) — WebUI 框架

## 📮 联系

- 作者：Leopold（[leopold.loc.cc](https://leopold.loc.cc/)）
- 项目主页：https://github.com/leop017/omnidoc-pro
- 商业授权咨询：leop@astermail.org
- 提交 Issue 请遵循 [贡献指南](./CONTRIBUTING.md) 中的格式规范
