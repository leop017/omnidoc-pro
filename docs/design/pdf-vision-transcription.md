# 设计方案：扫描版 PDF 的视觉模型转写（PDF Vision）

- 状态：P1、P2 已实施（2026-12-15，`omnidoc/ai/pdf_vision.py`，CLI `--pdf-vision`，WebUI 复选框）· P3 未实施
- 基线：omnidoc-pro 0.3.11，MarkItDown 0.1.10
- 关联模块：`omnidoc/engines/markitdown_engine.py`、`omnidoc/ai/llm_service.py`、`omnidoc/core/config.py`、`omnidoc/processors/pipeline.py`

---

## 0. 目标与非目标

**目标**

1. 让**没有文字层**的 PDF 页面（扫描件、拍照件）能产出正文，复用现有的 OpenAI 兼容 LLM 配置（含本地 Ollama / vLLM），**不引入 Tesseract 等重依赖**。
2. 默认关闭，opt-in 启用；未启用时任何输出与 0.3.11 **逐字节一致**（与 0.3.x 零风险原则一致）。
3. 混合 PDF（部分页有文字层、部分页是扫描）只转写缺文字的页，有文字层的页继续用 MarkItDown 的结果。

**非目标**

- 不做传统 OCR 引擎集成，不输出字符坐标 / 置信度；
- 不改 DOCX / XLSX 深度引擎的图片处理（另立议题）；
- 不改变 `DocumentResult` 对外契约，只在 `metadata` 里增加字段。

---

## 1. 现状与实证

### 1.1 现有"识图"能力覆盖不到 PDF

| 来源 | 是否调用视觉模型 | 路径 |
|---|---|---|
| jpg / png 等图片 | 是 | MarkItDown `_image_converter.py`（`llm_client`） |
| PPTX 内嵌图 | 是 | MarkItDown `_pptx_converter.py`，结果写入 alt |
| 网页里 alt 为空的图 | 是 | OmniDoc `LLMEnhancer.enhance()` |
| **PDF** | **否** | MarkItDown `_pdf_converter.py` 不使用 `llm_client`，输出中也没有图片引用 |
| DOCX / XLSX（深度引擎） | 否 | 图片被丢弃，没有引用 |

### 1.2 本地复现（2026-12-15，MarkItDown 0.1.10）

构造两份 PDF：`mixed.pdf`（第 1、3 页有文字层，第 2 页是整页图片）与 `scan.pdf`（3 页全是图片）。

| 文件 | MarkItDown 输出 | 每页文字数（pypdfium2） | 每页文字数（pdfplumber） |
|---|---|---|---|
| mixed.pdf | `Page one real text layer\n\n\f\fPage three real text` | `[24, 0, 20]` | `[24, 0, 20]` |
| scan.pdf | 空字符串 | `[0, 0, 0]` | `[0, 0, 0]` |

结论：

- 纯扫描件在 `MarkItDownEngine.convert_document()` 中得到空 Markdown，被判为 `ERROR`（"转换结果为空"），pipeline 直接跳过，用户拿不到任何内容；
- 混合件**静默丢页**，状态为 `OK`，下游无从察觉；
- 每页文字数可以零成本、确定性地检测；
- MarkItDown 走 pdfminer `extract_text` 路径时，页与页之间用 `\f` 分隔，可据此按页回填（见 §2.4）。

渲染开销：pypdfium2 以 150 DPI 渲染一页 A4 约 0.06–0.07 秒，PNG 16–75 KB。

---

## 2. 设计

### 2.1 总体流程

```
MarkItDown 转换 PDF（不变）
        │
        ▼
llm.pdf_vision 关闭？ ──是──▶ 原样返回（与 0.3.11 一致）
        │否
        ▼
逐页统计文字层字符数（pypdfium2）
        │
        ▼
没有"缺文字页"？ ──是──▶ 原样返回
        │否
        ▼
缺文字页 → 渲染 PNG → 视觉模型逐字转写（复用 client 与并发上限）
        │
        ▼
按页回填正文 → 写 metadata → 状态按最终正文重新判定
```

插入点在 `MarkItDownEngine.convert_document()` 中 `_convert()` 之后、判定 `OK/ERROR` 之前。这样纯扫描件转写成功后自然变为 `OK`，后续的清洗、分块照常运行；不需要改 pipeline。

### 2.2 缺文字页检测

- 用 pypdfium2 `page.get_textpage().get_text_range()`，`strip()` 后字符数 `< pdf_vision_min_chars`（默认 `16`）即判为缺文字页；
- 页数上限 `pdf_vision_max_pages`（默认 `50`）：缺文字页超过上限时只转写前 N 页，并加 warning 写明跳过的页码，防止一份 500 页扫描件意外产生大额 API 费用。

### 2.3 渲染与转写

- 渲染：`page.render(scale=dpi/72)`，`pdf_vision_dpi` 默认 `150`，长边超过 2000 px 时等比缩小；编码为 PNG 后以 data URI 发送（沿用 `_to_data_uri` 的格式）；
- 转写 prompt **独立于** `llm.prompt`（后者是"描述图片"），默认：

  > 逐字转写这一页中的全部文字，输出 Markdown。保留标题层级、列表和表格结构。不要添加原文没有的内容，不要总结，不要解释。无法辨认的字用 □ 代替。

  可通过 `llm.pdf_vision_prompt` 覆盖；
- 并发与超时：复用 `_run_bounded()` 与 `max_concurrency` / `timeout`，含"运行中事件循环"兼容分支；
- 输出清洗：去掉模型可能包裹的 ```` ```markdown ```` 围栏。

### 2.4 按页回填

1. MarkItDown 输出按 `\f` 切分，段数等于页数时，用转写结果替换对应缺文字页的段，再用 `\n\n` 拼接（同时去掉 `\f`）；
2. 段数不等于页数时（MarkItDown 走了 pdfplumber 表单路径，没有 `\f`），退化为：有文字层的页用 pdfplumber `page.extract_text()`，缺文字页用转写结果，按页序拼接，并加 warning "该 PDF 已按页重新抽取，表格格式可能与 MarkItDown 不同"；
3. 纯扫描件（全部页缺文字）直接按页拼接转写结果。

每页转写结果前加 HTML 注释 `<!-- omnidoc:vision page=N -->`，便于溯源；清洗阶段不会删除它，分块偏移量不受影响。

### 2.5 元数据与告警

`result.metadata`（结果级，`--json` 顶层输出，不复制进 chunk）增加：

```json
{
  "pdf_vision": {
    "pages_total": 12,
    "pages_transcribed": [2, 5, 6],
    "pages_failed": [],
    "pages_skipped": [],
    "model": "qwen2.5-vl"
  }
}
```

单页失败只记 warning 和 `pages_failed`，该页留空，不影响其他页；全部失败时保持原状态（纯扫描件仍是 `ERROR`）并汇总前 3 条错误。

### 2.6 与现有 LLM 增强的关系

- 转写结果是正文，不是图片引用，`LLMEnhancer.enhance()` 不会对它重复调用模型；
- `offline_mode=True` 时跳过，与现有 LLM 行为一致；
- 不经过 MarkItDown 的 `llm_client`，不受 `llm.prompt` 影响。

### 2.7 配置变更（`LlmSettings`）

```python
pdf_vision: bool = False          # 总开关，默认关闭
pdf_vision_prompt: str = ""       # 空 = 使用内置转写 prompt
pdf_vision_dpi: int = 150
pdf_vision_min_chars: int = 16    # 少于此字符数视为缺文字页
pdf_vision_max_pages: int = 50    # 单文件最多转写页数
```

CLI 增加 `--pdf-vision`；WebUI 的 LLM 面板增加一个复选框与说明文字（"会把扫描页图片发送给所配置的模型"）。

### 2.8 依赖

- 新增可选依赖 `vision = ["pypdfium2>=4.30"]`，并加入 `[full]`；
- pypdfium2 为 Apache-2.0 / BSD-3-Clause，与 GPL-3.0-or-later 及商业授权均兼容；wheel 约 9 MB，自带 PDFium 二进制，Windows / Linux / macOS 均有预编译包；
- 未安装时开启 `pdf_vision`：给出 `pip install "omnidoc-pro[vision]"` 提示并跳过，不报错。

---

## 3. 测试计划

- **默认不变**：`pdf_vision=False` 时，对现有 PDF 夹具输出逐字节对比；
- **检测**：用 reportlab 生成 `mixed.pdf` / `scan.pdf` 夹具，断言缺文字页为 `[2]` / `[1, 2, 3]`；
- **回填**：用假 client（返回固定文本）验证 `\f` 路径与 pdfplumber 退化路径的页序、HTML 注释、`metadata`；
- **状态**：纯扫描件转写成功 → `OK`；全部失败 → `ERROR` 且有汇总告警；
- **上限**：缺文字页超过 `max_pages` 时只调用 N 次，warning 列出跳过页；
- **离线**：`offline_mode=True` 时不调用 client；
- **分块**：转写后分块满足 `doc.text[start:end] == chunk.text`；
- **Windows**：纳入现有 `test-windows` 任务（pypdfium2 有 win_amd64 wheel）。

---

## 4. 风险与对策

| 风险 | 对策 |
|---|---|
| 模型改写、补全或漏字，数字和表格尤其容易出错 | prompt 明确要求逐字、不补全；`metadata` 标出转写页，下游可降权或人工复核；文档说明质量取决于所选模型 |
| 费用失控 | 默认关闭；`max_pages` 上限；只转写缺文字页 |
| 隐私：扫描页被发到远程 API | 默认关闭；WebUI 明示；README 推荐本地 Ollama / vLLM 视觉模型 |
| 弱模型不支持图片输入 | 首页失败即带上模型返回的错误信息，提示更换支持视觉的模型 |
| MarkItDown 后续改变 `\f` 分隔行为 | 段数校验 + pdfplumber 退化路径；测试固定该行为，升级时能立即发现 |
| 有文字层但是乱码（错误嵌入字体） | 本期不处理；后续可加"可打印字符比例"作为第二判据 |

---

## 5. 实施阶段与验收

1. **P1**：配置项、检测、渲染、转写、`\f` 回填、纯扫描件、metadata、单测。验收：§3 全部通过，覆盖率不低于 85%，默认输出逐字节不变。
2. **P2**：pdfplumber 退化路径、CLI / WebUI 开关、README 与发布说明。
3. **P3（可选）**：乱码文字层判据；DOCX 内嵌图片同样走视觉模型描述。

---

## 6. 备选方案与否决理由

| 方案 | 否决理由 |
|---|---|
| 集成 Tesseract / PaddleOCR | 系统级依赖或数百 MB 模型，Windows 打包困难，违背轻量定位 |
| 直接把 `llm.prompt` 改成"转写" | MarkItDown 的 PDF 转换根本不调用模型，改 prompt 无效；且会把普通配图也"转写" |
| 整份 PDF 交给多模态模型 | 费用高、长文档超出上下文，且会丢掉已有的高质量文字层 |
| MarkItDown 插件（`enable_plugins`） | 需要在插件里重复实现 LLM 配置、并发与 SSRF 外的安全约束，且难以与 OmniDoc 的 metadata 对齐 |
