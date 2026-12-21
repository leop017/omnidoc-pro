# 发布说明索引

每个版本一个文件，命名 `X.Y.Z.md`。push `vX.Y.Z` tag 时由 `.github/workflows/release.yml` 自动查找对应文件作为 release notes（也可用 `scripts/release.py release vX.Y.Z` 手动附带）。

## 版本

- [0.6.1](./0.6.1.md) — 合并单元格的数字默认只留在首格（`--merge-fill`）；反斜杠加 `<`、词中下划线转义修正
- [0.6.0](./0.6.0.md) — Word Markdown 默认保留表格；`<tag>` 类文字不再被吞；README 加入 OfficeDocBench 跑分
- [0.5.9](./0.5.9.md) — Word 增强 md 大文档提速（表格处理只解析一次 HTML），输出不变
- [0.5.8](./0.5.8.md) — 增强 md 合并单元格值填充到每一格；Word 表格以首行为表头，不再有空表头行
- [0.5.7](./0.5.7.md) — 图片地址含成对括号（如 `a_(1).png`）时 LLM 图片描述拿到完整 URL
- [0.5.6](./0.5.6.md) — 零风险修复：兼容 Mistral 推理模型的列表 content、MiniMax 200 错误不再假成功、内容为 docx 的 .doc 可转换、围栏旁空白行合并
- [0.5.5](./0.5.5.md) — 零风险修复：多行 LLM 图片描述不再渗出引用块、LLM 配置去首尾空白、`.xhtml` 连续行不再被删、推理模型连接测试等
- [0.5.4](./0.5.4.md) — 修复默认清洗把连续相同的列表项合并（静默丢数据）；README 增加 WebUI orjson 漏洞安全提示
- [0.5.3](./0.5.3.md) — 零风险修复：Word 增强 md 纵向合并错位、Excel 单行表 json 表头、URL `;params`、代码块内图片描述等；Excel 公式无缓存值时给出警告
- [0.5.2](./0.5.2.md) — 新增 CLI `--no-clean` / WebUI「关闭默认清洗」，避免发票、对账单中的重复行和 `[n]`、`- n -` 被删；修复 Excel html 表头内连锁合并错位
- [0.5.1](./0.5.1.md) — 零风险修复：Excel html 两级表头错位、PDF 视觉转写异常时保留原文、分块导出写入失败不中断批处理
- [0.5.0](./0.5.0.md) — 零风险修复：Deep Engine html/json 输出不再被 Markdown 清洗、docx 数字去转义、纯文本网页原样输出、IDN 域名与非 ASCII 重定向、非 http(s) 网址提示；README 与 CLI 帮助更正；WebUI 署名链接
- [0.3.19](./0.3.19.md) — 修复 0.3.18 审计与外部审查问题：清洗白名单、多表 JSON、URL 凭据与 API Key 脱敏、JSONL 行分隔符、Word 表格竖线等；Excel 大表提速约 45%；WebUI 加作者署名
- [0.3.18](./0.3.18.md) — 修复审计发现的问题：大小写不同的同名文件互相覆盖、行内三反引号误判为代码块、大文件回显检测占用内存、图片路径编码、PyPI token 泄露等；WebUI 在 Windows 系统代理下启动 502
- [0.3.17](./0.3.17.md) — docx 默认 Markdown 去掉冗余转义（编号、金额、日期可检索）；中文句号后无空格也能分句；新增 `--strict` 退出码
- [0.3.16](./0.3.16.md) — 修复四轮代码复查发现的问题：表格行误删、长文件名、网页编码与类型、Excel 整数、LLM 提供商写法、exe 拖放转换、LLM 重分块失败、分块策略别名；CI 校验 tag 与版本号一致
- [0.3.15](./0.3.15.md) — 修复：CLI `-f` 校验、降级时保留失败原因；新增 `--encoding` 指定文本编码
- [0.3.14](./0.3.14.md) — MarkItDown 升级到 0.1.10：可配置资源上限、网页抓取 100 MB 上限、离线模式说明
- [0.3.13](./0.3.13.md) — 修复：URL 来源不读本地图片、WebUI 显示错误原因、PDF 视觉转写 metadata 改为结果级
- [0.3.12](./0.3.12.md) — 扫描版 PDF 视觉模型转写（可选，默认关闭）+ CLI / WebUI 开关
- [0.3.11](./0.3.11.md) — 质量修复：按 token 分块 + 超长句切分 + URL userinfo 不外泄 + 多 IP 回退 + URL 去重豁免 + Windows CI 与覆盖率门禁 + 元数据维护
- [0.3.10](./0.3.10.md) — 零风险修复：URL 抓取适配 urllib3 响应（P0）+ 代码块内 # 不再当标题 + 运行中事件循环的 LLM 增强 + URL source_format
- [0.3.9](./0.3.9.md) — 零风险修复：LLM 图片 URL 净化（angle-bracket + title）+ WebUI 离线契约对齐
- [0.3.8](./0.3.8.md) — 零风险修复：URL 抓取 charset 解析（带引号 charset / 未知 codec 回退 UTF-8）
- [0.3.7](./0.3.7.md) — 零风险修复：CleaningSettings.enabled 实现 + WebUI LLM provider 透传
- [0.3.6](./0.3.6.md) — 零风险修复：WordBuilder `suffix` 字段由 `doc` 改为 `docx`（_word.py）
- [0.3.4](./0.3.4.md) — 三项零风险修复：Excel 增强 Markdown ≥2×2 合并列对齐 / 全部工作表缺失零诊断 ERROR / URL 重定向 scheme 防护
- [0.3.3](./0.3.3.md) — Excel 增强 Markdown 合并单元格腿范围 off-by-one 修复（_excel.py）
- [0.3.2](./0.3.2.md) — Excel 深度引擎 3 项零风险修复（HTML 错位 / Markdown 双转义 / 空表零诊断）
- [0.3.1](./0.3.1.md) — LLM 增强返回新对象时的 re-chunk 一致性修复
- [0.3.0](./0.3.0.md) — WebUI 并发批量转换防护（URL 输入框 scheme 校验 + rag_failed 状态提示）
- [0.2.9](./0.2.9.md) — 降级链 DEGRADED 语义 + 广度依赖完整化 + Ollama 入口 + CSV 排重 + 分块异常标记
- [0.2.8](./0.2.8.md) — Ollama provider 感知门控 + 全角句界正则 + 图片 MIME 魔数嗅探
- [0.2.7](./0.2.7.md) — LLM 图像描述本地非图片文件守卫（零风险）
- [0.2.6](./0.2.6.md) — 发布脚本 / 配置 / 健壮性零风险加固（11 项）
- [0.2.5](./0.2.5.md) — 0.2.x 审计回归修复（URL 抓取 charset + 0-chunk 退出码）
- [0.2.4](./0.2.4.md) — 可跳过 sheet 不误报 DEGRADED + 分块元数据嵌套 list 隔离 + 写盘韧性 + CLI 输出净化
- [0.2.3](./0.2.3.md) — 多 sheet 文件保护 + 分块偏移 round-trip + 图片 URL 净化
- [0.2.2](./0.2.2.md) — 部分成功语义修复（DEGRADED）+ LLM 增强后重分块 + 结构保留
- [0.2.1](./0.2.1.md) — 深度代码评估修复：安全加固（SSRF/LLM图像）+ 数据一致性（文件名去重/降级链）+ 工程质量
- [0.2.0](./0.2.0.md) — RAG 分块结果可下载（JSONL）+ 分块参数前置校验
- [0.1.9](./0.1.9.md) — WebUI 下载功能（转换结果文件化 / gr.File 输出）
- [0.1.8](./0.1.8.md) — Gradio 6 兼容性修复（theme 迁移 / show_copy_button / launch 收敛）
- [0.1.7](./0.1.7.md) — 分块元数据准确性修复（chunk_count / 偏移量 / 类型卫生）
- [0.1.6](./0.1.6.md) — 打通 `max_chunk_size` 契约（config / CLI / WebUI 端到端）
- [0.1.5](./0.1.5.md) — 安全加固 + 鲁棒性修复（SSRF / .xls / Markdown 分块 / CI ref）
- [0.1.4](./0.1.4.md) — 真实 Bug 修复 + Excel 合并单元格与分块策略改进
- [0.1.3](./0.1.3.md) — 发布测试门禁 + 代码清理
- [0.1.2](./0.1.2.md) — 发布流程完善 + 文档维护
- [0.1.1](./0.1.1.md) — 修复 + CI 自动化
- [0.1.0](./0.1.0.md) — 首次公开发布
