## 方案结论

当前方案在架构上是可行的，适合多文档、长文档问答。

核心思路是两阶段检索：

1. 先做文档级路由，快速判断问题应该落到哪几份文档上。
2. 再做文档内精定位，在候选文档中找到最相关的章节、页码和上下文。

这个思路的价值在于：

1. 第一阶段解决“去哪个文档找”。
2. 第二阶段解决“去文档的哪一部分找”。
3. 避免把所有文档直接切块后混在一起检索，降低误召回。

## 当前实现状态

当前 [main.py](main.py) 已经实现了下面这些能力：

1. 文档解析
支持 PDF 和 TXT，按页或按固定字符数切分文本。

2. 文档摘要生成
通过 LLM 生成整篇文档摘要，作为文档级表示。

3. 文档级向量检索
将摘要写入 Chroma，查询时先召回最相关文档。

4. 简单页级定位
当前不是通过 PageIndex 精定位，而是对候选文档做关键词重叠打分，再扩展前后页组成上下文。

所以，当前代码是一个“摘要检索 + 简单页级定位”的原型，还不是“摘要检索 + PageIndex 精定位”的完整版本。

## 目标流程

推荐把整个流程明确拆成两个阶段。

### 阶段一：文档入库

1. 传入 PDF 或 TXT 文档。
2. 提取文档文本和基础元信息。
3. 生成文档摘要。
4. 将摘要写入文档级向量库，用于后续文档路由。
5. 同时为原始文档构建 PageIndex 树结构，用于文档内精定位。
6. 保存摘要索引和 PageIndex 索引之间的映射关系。

这一阶段的产物应该至少包括：

1. 文档基础信息：文档名、路径、页数、入库时间。
2. 文档摘要。
3. 摘要向量库中的文档 ID。
4. PageIndex 的文档 ID。
5. 可选的原始页文本缓存。

### 阶段二：问答查询

1. 用户输入问题。
2. 用问题去检索摘要向量库，召回 top-k 候选文档。
3. 对每篇候选文档调用 PageIndex，先查看结构树，再定位相关章节或页码范围。
4. 只提取少量高相关页面内容，而不是整篇文档。
5. 将这些局部上下文交给 LLM 生成最终答案。
6. 返回答案时附带来源文档和页码范围。

## 推荐的数据结构

建议维护一个文档注册表，避免摘要库、PageIndex 和本地缓存各自为政。

示例：

```json
{
	"doc_id": "annual_report_2024",
	"source_path": "./docs/annual_report_2024.pdf",
	"summary_store_id": "annual_report_2024",
	"pageindex_doc_id": "7d8e8b0f-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
	"title": "2024 年年度报告",
	"total_pages": 138,
	"summary": "这是一份关于公司经营情况、财务表现和未来规划的年度报告。",
	"ingested_at": "2026-05-23T10:00:00"
}
```

如果后面需要持久化查询链路，建议再加：

1. `status`：是否已完成摘要、是否已完成 PageIndex 建树。
2. `version`：文档内容版本，避免重复索引旧文件。
3. `hash`：文件内容哈希，用于去重和增量更新。

## 为什么适合接入 PageIndex

PageIndex 更适合承担第二阶段，也就是文档内精定位，而不是替代第一阶段的多文档路由。

原因有三个：

1. 摘要向量库擅长做多文档粗召回，成本低、速度快。
2. PageIndex 擅长在单文档内部按结构树做推理式定位，比简单页级关键词匹配更稳定。
3. 两者组合后，能把检索成本集中在少量候选文档上，减少无效上下文。

## 当前版本的主要缺口

当前原型和目标流程之间主要差了下面几项：

1. 还没有真正调用 PageIndex。
当前页级定位仍然是关键词重叠，不是通过结构树和页码范围来推理检索。

2. 页级缓存只在内存中。
摘要库可以持久化，但页内容缓存依赖进程内状态，重启后链路不完整。

3. 摘要只取文档前部的一部分内容。
长文档如果前几页主要是封面、目录或免责声明，文档级召回会失真。

4. 中文页级打分过于粗糙。
简单的 `\w+` 词重叠对中文不稳定，容易错过真正相关页面。

5. 文档 ID 直接使用文件名。
同名文件、版本更新或跨目录文件时容易发生冲突。

## 建议的最小落地版本

如果先追求尽快跑通，建议按下面的最小版本实现：

1. 保留摘要向量库，继续做多文档粗召回。
2. 每份文档入库时，同时调用 PageIndex 建树。
3. 查询时对候选文档调用 `get_document_structure()` 找相关章节。
4. 再调用 `get_page_content()` 抓取少量相关页。
5. 用这些精定位后的上下文回答问题。

这样改动最小，但能把 README 里的“通过 PageIndex 详细解析定位问题”真正落到代码里。

## 后续可优化方向

1. 摘要从“整篇截断摘要”改成“分段摘要聚合”，减少长文档前部偏置。
2. 给最终答案附加引用来源，如文档名、页码、章节标题。
3. 为查询增加重排序步骤，避免多个候选文档混入低相关页。
4. 加入文档去重、更新和增量索引机制。
5. 对扫描版 PDF 单独处理，必要时切换到 OCR 更强的解析链路。

## Web 控制台

当前目录已经新增一套 FastAPI + Vue 的 Web 控制台，支持：

1. 在线上传 PDF、TXT、Markdown 文档并解析。
2. 查看所有已入库文档的摘要。
3. 查看单个文档的 PageIndex 结构树、原始 JSON 和输入 Markdown。
4. 在当前知识库上直接发起问答查询。

### 目录结构

1. 后端入口： [web_api.py](web_api.py)
2. Web 依赖： [requirements-web.txt](requirements-web.txt)
3. Vue 前端： [frontend](frontend)

### 首次安装

在虚拟环境里安装后端依赖：

```bash
source /home/xy/work/rag/rag_venv/bin/activate
cd /home/xy/work/rag/myRag
python -m pip install -r requirements-web.txt
```

安装前端依赖并构建：

```bash
cd /home/xy/work/rag/myRag/frontend
npm install
npm run build
```

### 启动方式

生产/单服务方式：

```bash
source /home/xy/work/rag/rag_venv/bin/activate
cd /home/xy/work/rag/myRag
uvicorn web_api:app --host 0.0.0.0 --port 8000
```

如果希望一键启动/关闭，也可以直接使用脚本：

```bash
cd /home/xy/work/rag/myRag
./start_web.sh
./stop_web.sh
```

启动后直接访问：

```text
http://127.0.0.1:8000/
```

前后端分离开发方式：

1. 后端：

```bash
source /home/xy/work/rag/rag_venv/bin/activate
cd /home/xy/work/rag/myRag
uvicorn web_api:app --host 0.0.0.0 --port 8000 --reload
```

2. 前端：

```bash
cd /home/xy/work/rag/myRag/frontend
npm run dev
```

Vite 已在 [frontend/vite.config.js](frontend/vite.config.js) 中代理 `/api` 到 `http://127.0.0.1:8000`。