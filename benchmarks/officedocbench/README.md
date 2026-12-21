# OfficeDocBench v2.1 跑分

[OfficeDocBench](https://github.com/sunholo-data/ailang-parse/tree/main/benchmarks/officedocbench) 是一个公开的 Office 文档解析基准：87 个文件、11 种格式，标准答案直接从源文件的 Office XML 读出，评分代码和每个解析器的逐文件结果都公开。本目录是 OmniDoc Pro 的接入代码和本地跑分结果。

## 结果（2026-12-21，OmniDoc Pro 0.6.0）

**综合**是能解析的文件上的平均分；**计入不支持**把解析失败和不支持的格式按 0 分计。两个都要看。

| 解析器 | 能解析 | 综合 | 计入不支持 | DOCX | XLSX | PPTX |
|---|---|---|---|---|---|---|
| Pandoc 3.14 | 79/87 | 81.0 | 73.5 | 79.1 | 84.4 | 69.1 |
| Kreuzberg 4.10.4 | 83/87 | 74.7 | 71.2 | 70.0 | 88.0 | 58.2 |
| Docling 2.152.0 | 84/87 | 73.4 | 70.9 | 70.1 | 85.3 | 68.9 |
| **OmniDoc Pro 0.6.0** | 73/87 | **70.3** | **59.0** | **58.3** | **83.7** | 72.8 |
| MarkItDown 0.1.5 | 73/87 | 68.4 | 57.4 | 54.6 | 82.3 | 72.8 |
| OmniDoc Pro 0.5.9 | 73/87 | 64.4 | 54.1 | 44.9 | 83.7 | 72.8 |

- 其他解析器的成绩取自 [官方公布结果](https://www.sunholo.com/ailang-parse/benchmarks.html)（2026-11-24 运行）。本地用同一套脚本重跑 MarkItDown 0.1.5 得 57.39，与公布的 57.4 逐文件一致。
- 榜首 AILANG Parse（98.1）是基准作者自己的解析器，按这些测试开发，未列入上表。

## 怎么读这些数字

- **能解析的文件上，OmniDoc 和 Docling 接近**（70.3 对 73.4）。「计入不支持」差距主要来自 OpenDocument 格式：12 个 `.odt` / `.ods` / `.odp` 文件 OmniDoc 不支持，按 0 分计，约占 13.8 分。
- **XLSX 是强项**：整数输出 `50000` 而不是 `50000.0`，没有 `NaN` / `Unnamed` 填充。
- **DOCX 从 0.5.9 的 44.9 提到 58.3**：0.6.0 起 Word 默认输出 Markdown 表格（旧版把每个单元格拆成一段），并修复了 `<inline-image>` 这类文字被当成 HTML 标签吞掉的问题。
- PPTX、HTML、EPUB、CSV 等由 MarkItDown 引擎处理，分数与 MarkItDown 相同。
- 两个失败文件（`challenge_footnotes.docx`、`challenge_threaded_comments.xlsx`）是基准故意损坏的恢复测试，MarkItDown 也解析失败。

## 主要失分

每项是 0.6.0 默认模式下按 100 分计丢掉的分数，合计 41.0。

| 类别 | 失分 | 说明 |
|---|---|---|
| 不支持 OpenDocument | 13.8 | 12 个 odt / ods / odp 文件 |
| 文档元数据 | 6.3 | 输出不含标题、作者、日期 |
| 批注 | 3.9 | Word / Excel 批注不输出 |
| 表格 | 3.8 | 一半来自交给 MarkItDown 的 `.md` 网格表和 `.tsv`；其余是合并区按值填充（不标记合并）和 Excel 删除空行后行号偏移 |
| 行内格式 | 2.4 | 下划线、颜色、上下标无法用 Markdown 表达 |
| 解析失败 | 2.3 | 上面两个损坏文件 |
| 修订痕迹 | 2.2 | 插入直接接受、删除直接丢弃，没有修订标记 |

## 接入说明

适配器按基准规则「只读取输出中明确存在的结构」把 Markdown 交给基准共用的读取器（与 MarkItDown 相同），另外映射两类 OmniDoc 输出中明确存在的信息：

- `<!-- source: f | sheet: 名称 | ... -->` 注释行 → 工作表名称（OmniDoc 用注释而不是标题标注工作表）。
- mammoth 风格的脚注列表 → 脚注。基准自带的 MarkItDown 适配器不映射这一项，去掉后 OmniDoc 约低 0.8 分（设置 `OMNIDOC_ODB_NO_FOOTNOTES=1`）。

运行配置为 CLI 默认值：深度引擎优先、失败降级到 MarkItDown、离线（不调用 LLM）。

## 复现

```bash
git clone https://github.com/sunholo-data/ailang-parse.git
cd ailang-parse
cp /path/to/omnidoc-pro/benchmarks/officedocbench/omnidoc_adapter.py \
   /path/to/omnidoc-pro/benchmarks/officedocbench/omnidoc_worker.py \
   benchmarks/officedocbench/adapters/
cp /path/to/omnidoc-pro/benchmarks/officedocbench/run_omnidoc.py benchmarks/officedocbench/

# 评分环境：pip install jsonschema markdown-it-py beautifulsoup4
# OmniDoc 环境：pip install "omnidoc-pro[full]"
OMNIDOC_PYTHON=/path/to/omnidoc-venv/bin/python \
  python benchmarks/officedocbench/run_omnidoc.py omnidoc omnidoc-enhanced
```

结果写到 `benchmarks/officedocbench/results_local/<variant>/results.json`，格式与官方结果文件相同。评分脚本会调用 `ailang --version` 记录版本，没装 AILANG 时放一个输出任意版本号的同名脚本到 `PATH` 即可，只影响结果里的版本字段。
