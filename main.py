import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from langchain_community.vectorstores import Chroma
from langchain_core.documents import Document
from langchain_core.prompts import PromptTemplate
from langchain_openai import ChatOpenAI

import pdfplumber


CURRENT_DIR = Path(__file__).resolve().parent
PAGEINDEX_ROOT = CURRENT_DIR.parent / "PageIndex"
DEFAULT_DEEPSEEK_API_BASE = "https://api.deepseek.com/v1"
PAGEINDEX_SOURCE_VERSION = 2


def _load_runtime_env() -> None:
    for env_path in (CURRENT_DIR / ".env", CURRENT_DIR.parent / ".env", PAGEINDEX_ROOT / ".env"):
        if env_path.exists():
            load_dotenv(env_path, override=False)

    load_dotenv(override=False)

    if not os.getenv("OPENAI_API_KEY") and os.getenv("CHATGPT_API_KEY"):
        os.environ["OPENAI_API_KEY"] = os.getenv("CHATGPT_API_KEY", "")
    if not os.getenv("OPENAI_API_BASE") and os.getenv("OPENAI_BASE_URL"):
        os.environ["OPENAI_API_BASE"] = os.getenv("OPENAI_BASE_URL", "")
    if not os.getenv("DEEPSEEK_API_BASE") and os.getenv("DEEPSEEK_BASE_URL"):
        os.environ["DEEPSEEK_API_BASE"] = os.getenv("DEEPSEEK_BASE_URL", "")


def _get_env_value(*keys: str) -> Optional[str]:
    for key in keys:
        value = os.getenv(key)
        if value:
            return value.strip()
    return None


def _resolve_model_provider(model_name: str) -> Tuple[str, str]:
    normalized_model = (model_name or "").strip().removeprefix("litellm/")
    if normalized_model.startswith("openai/"):
        return "openai", normalized_model.split("/", 1)[1]
    if normalized_model.startswith("deepseek/"):
        return "deepseek", normalized_model.split("/", 1)[1]
    if normalized_model.lower().startswith("deepseek"):
        return "deepseek", normalized_model
    return "openai", normalized_model


def _prepare_pageindex_model(model_name: str) -> str:
    normalized_model = (model_name or "").strip().removeprefix("litellm/")
    provider, provider_model = _resolve_model_provider(normalized_model)
    if provider != "deepseek":
        return normalized_model

    deepseek_api_key = _get_env_value("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "CHATGPT_API_KEY")
    if deepseek_api_key and not os.getenv("DEEPSEEK_API_KEY"):
        os.environ["DEEPSEEK_API_KEY"] = deepseek_api_key

    deepseek_api_base = _get_env_value(
        "DEEPSEEK_API_BASE",
        "DEEPSEEK_BASE_URL",
        "OPENAI_API_BASE",
        "OPENAI_BASE_URL",
    )
    if deepseek_api_base and not os.getenv("DEEPSEEK_API_BASE"):
        os.environ["DEEPSEEK_API_BASE"] = deepseek_api_base

    return f"deepseek/{provider_model}"


def _resolve_default_llm_model(model_name: Optional[str] = None) -> str:
    if model_name and model_name.strip():
        return model_name.strip()

    configured_model = _get_env_value("RAG_LLM_MODEL", "LLM_MODEL")
    if configured_model:
        return configured_model

    if _get_env_value("DEEPSEEK_API_KEY"):
        return "deepseek-chat"

    return "gpt-3.5-turbo"


def build_chat_llm(model_name: str, temperature: float = 0) -> ChatOpenAI:
    provider, provider_model = _resolve_model_provider(model_name)
    llm_kwargs: Dict[str, Any] = {
        "model_name": provider_model,
        "temperature": temperature,
    }

    if provider == "deepseek":
        deepseek_api_key = _get_env_value("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "CHATGPT_API_KEY")
        if not deepseek_api_key:
            raise ValueError("未找到 DeepSeek API Key，请在 .env 中配置 DEEPSEEK_API_KEY。")

        llm_kwargs["openai_api_key"] = deepseek_api_key
        llm_kwargs["openai_api_base"] = (
            _get_env_value(
                "DEEPSEEK_API_BASE",
                "DEEPSEEK_BASE_URL",
                "OPENAI_API_BASE",
                "OPENAI_BASE_URL",
            )
            or DEFAULT_DEEPSEEK_API_BASE
        )
    else:
        openai_api_key = _get_env_value("OPENAI_API_KEY", "CHATGPT_API_KEY")
        openai_api_base = _get_env_value("OPENAI_API_BASE", "OPENAI_BASE_URL")
        if not openai_api_key:
            raise ValueError("未找到 OpenAI API Key，请在 .env 中配置 OPENAI_API_KEY 或 CHATGPT_API_KEY。")
        if openai_api_key:
            llm_kwargs["openai_api_key"] = openai_api_key
        if openai_api_base:
            llm_kwargs["openai_api_base"] = openai_api_base

    return ChatOpenAI(**llm_kwargs)


_load_runtime_env()

if str(PAGEINDEX_ROOT) not in sys.path:
    sys.path.insert(0, str(PAGEINDEX_ROOT))

from pageindex import PageIndexClient


# ================== 1. 文档解析与预处理 ==================

class DocumentParser:
    """支持 PDF、TXT 和 Markdown 文档，提取摘要生成所需的分页文本。"""

    @staticmethod
    def parse_pdf(file_path: str) -> List[Dict[str, Any]]:
        pages = []
        with pdfplumber.open(file_path) as pdf:
            for i, page in enumerate(pdf.pages, start=1):
                text = page.extract_text()
                if text and text.strip():
                    pages.append({
                        "page_num": i,
                        "text": text.strip(),
                        "metadata": {"source": file_path, "page": i},
                    })
        return pages

    @staticmethod
    def parse_text(file_path: str, chars_per_page: int = 3000) -> List[Dict[str, Any]]:
        with open(file_path, "r", encoding="utf-8") as f:
            full_text = f.read()

        pages = []
        for i, start in enumerate(range(0, len(full_text), chars_per_page), start=1):
            page_text = full_text[start:start + chars_per_page]
            if page_text.strip():
                pages.append({
                    "page_num": i,
                    "text": page_text.strip(),
                    "metadata": {"source": file_path, "page": i},
                })
        return pages


# ================== 2. 文档摘要生成 ==================

class Summarizer:
    """使用 LLM 生成文档级摘要，供第一阶段文档路由使用。"""

    def __init__(self, llm_model: Optional[str] = None):
        self.llm = build_chat_llm(_resolve_default_llm_model(llm_model), temperature=0)

    def summarize_document(self, pages: List[Dict[str, Any]], doc_name: str) -> str:
        full_text = "\n".join([p["text"] for p in pages])
        if len(full_text) > 8000:
            full_text = full_text[:8000]

        prompt = PromptTemplate(
            template=(
                "请用中文为以下文档生成一个简洁摘要，突出核心主题、关键结论、时间范围（如有）和适用场景。"
                "\n\n文档名称：{doc_name}\n\n文档内容：{text}\n\n摘要："
            ),
            input_variables=["doc_name", "text"],
        )
        chain = prompt | self.llm
        summary = chain.invoke({"doc_name": doc_name, "text": full_text}).content
        return summary.strip()


# ================== 3. 持久化组件 ==================

class LocalHashEmbeddings:
    """本地可计算 embedding，用于离线环境下的摘要向量存储。"""

    def __init__(self, dimensions: int = 256):
        self.dimensions = dimensions

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self._embed_text(text) for text in texts]

    def embed_query(self, text: str) -> List[float]:
        return self._embed_text(text)

    def _embed_text(self, text: str) -> List[float]:
        vector = [0.0] * self.dimensions
        normalized_text = (text or "").strip().lower()
        if not normalized_text:
            return vector

        tokens = re.findall(r"[\w\u4e00-\u9fff]+", normalized_text)
        if not tokens:
            tokens = [normalized_text]

        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=16).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            weight = 1.0 + (digest[5] / 255.0)
            vector[bucket] += sign * weight

        magnitude = sum(value * value for value in vector) ** 0.5
        if magnitude == 0:
            return vector

        return [value / magnitude for value in vector]


class SummaryVectorStore:
    """使用向量数据库持久化摘要，并按相似度召回候选文档。"""

    def __init__(self, persist_dir: str):
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.embedding_model = LocalHashEmbeddings()
        self.summary_store = Chroma(
            collection_name="doc_summaries",
            embedding_function=self.embedding_model,
            persist_directory=str(self.persist_dir),
        )

    def add_document_summary(self, doc_id: str, summary: str, metadata: Dict[str, Any]):
        normalized_metadata = self._normalize_metadata(metadata)
        existing = self.summary_store.get(ids=[doc_id])
        if existing.get("ids"):
            self.summary_store.delete(ids=[doc_id])

        self.summary_store.add_texts(
            texts=[summary],
            metadatas=[normalized_metadata],
            ids=[doc_id],
        )

    def ensure_document_summary(self, doc_id: str, summary: str, metadata: Dict[str, Any]) -> None:
        normalized_metadata = self._normalize_metadata(metadata)
        existing = self.get_document_summary(doc_id)
        if existing and existing.get("summary") == summary and existing.get("metadata") == normalized_metadata:
            return

        self.add_document_summary(doc_id, summary, normalized_metadata)

    def get_document_summary(self, doc_id: str) -> Dict[str, Any]:
        result = self.summary_store.get(ids=[doc_id])
        ids = result.get("ids", [])
        if not ids:
            return {}

        documents = result.get("documents", [])
        metadatas = result.get("metadatas", [])
        return {
            "summary": documents[0] if documents else "",
            "metadata": metadatas[0] if metadatas else {},
        }

    def delete_document_summary(self, doc_id: str) -> None:
        if not doc_id:
            return

        existing = self.summary_store.get(ids=[doc_id])
        if existing.get("ids"):
            self.summary_store.delete(ids=[doc_id])

    def search_documents_by_query(self, query: str, k: int = 5) -> List[Tuple[Document, float]]:
        return self.summary_store.similarity_search_with_score(query, k=k)

    @staticmethod
    def _normalize_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
        normalized_metadata: Dict[str, Any] = {}
        for key, value in metadata.items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                normalized_metadata[key] = value
            else:
                normalized_metadata[key] = json.dumps(value, ensure_ascii=False, sort_keys=True)
        return normalized_metadata


class DocumentRegistry:
    """保存摘要索引、PageIndex 索引和源文档之间的映射关系。"""

    def __init__(self, registry_path: Path):
        self.registry_path = registry_path
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self.records = self._load()

    def _load(self) -> Dict[str, Dict[str, Any]]:
        if not self.registry_path.exists():
            return {}

        try:
            with open(self.registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}

        return data if isinstance(data, dict) else {}

    def save(self):
        with open(self.registry_path, "w", encoding="utf-8") as f:
            json.dump(self.records, f, ensure_ascii=False, indent=2)

    def register(self, record: Dict[str, Any]):
        self.records[record["doc_id"]] = record
        self.save()

    def get(self, doc_id: str) -> Dict[str, Any]:
        return self.records.get(doc_id, {})

    def contains(self, doc_id: str) -> bool:
        return doc_id in self.records

    def remove(self, doc_id: str) -> Dict[str, Any]:
        record = self.records.pop(doc_id, {})
        if record:
            self.save()
        return record


# ================== 4. PageIndex 精定位 ==================

class PageIndexLocator:
    """基于 PageIndex 结构树选择最相关的定位范围。"""

    def __init__(self, pageindex_client: PageIndexClient, llm_model: Optional[str] = None):
        self.pageindex_client = pageindex_client
        self.llm = build_chat_llm(_resolve_default_llm_model(llm_model), temperature=0)
        self.range_prompt = PromptTemplate(
            template=(
                "你是一个文档检索规划器。下面提供的是文档结构树 JSON。"
                "PDF 节点通常包含 start_index 和 end_index，表示页码范围；"
                "Markdown 节点通常包含 line_num，表示行号。"
                "\n\n请根据用户问题，从结构树中选择最相关的 1 到 {max_ranges} 个定位范围。"
                "\n返回严格 JSON，不要解释，不要输出 Markdown。"
                "\n返回格式如下："
                "\n{{\"ranges\": [{{\"start_location\": 12, \"end_location\": 15, \"reason\": \"...\"}}]}}"
                "\n要求："
                "\n1. 如果节点包含 start_index 和 end_index，就直接使用它们。"
                "\n2. 如果节点只有 line_num，就把 start_location 和 end_location 都设为该 line_num。"
                "\n3. 只返回整数范围。"
                "\n4. 如果无法判断，返回 {{\"ranges\": []}}。"
                "\n\n问题：{question}"
                "\n\n结构树：{structure}"
            ),
            input_variables=["question", "structure", "max_ranges"],
        )

    def locate_relevant_ranges(
        self,
        pageindex_doc_id: str,
        question: str,
        max_ranges: int = 2,
    ) -> List[Dict[str, Any]]:
        structure_json = self.pageindex_client.get_document_structure(pageindex_doc_id)
        if not structure_json:
            return []

        return self.locate_relevant_ranges_from_structure(
            question,
            structure_json,
            max_ranges=max_ranges,
        )

    def locate_relevant_ranges_from_structure(
        self,
        question: str,
        structure_json: str,
        max_ranges: int = 2,
    ) -> List[Dict[str, Any]]:
        if not structure_json:
            return []

        chain = self.range_prompt | self.llm
        response = chain.invoke(
            {
                "question": question,
                "structure": structure_json,
                "max_ranges": max_ranges,
            }
        ).content
        ranges = self._parse_ranges(response, max_ranges=max_ranges)
        if ranges:
            return ranges

        return self._fallback_ranges(question, structure_json, max_ranges=max_ranges)

    def extract_matching_nodes(
        self,
        structure_json: str,
        ranges: List[Dict[str, Any]],
        max_nodes: int = 8,
    ) -> List[Dict[str, Any]]:
        if not structure_json or not ranges:
            return []

        try:
            structure = json.loads(structure_json)
        except json.JSONDecodeError:
            return []

        nodes = self._flatten_nodes(structure)
        matched_nodes = []
        seen = set()

        for item in ranges:
            target_range = (item.get("start_location", 0), item.get("end_location", 0))
            for node in nodes:
                node_range = self._node_to_range(node)
                if not node_range:
                    continue
                if not self._ranges_overlap(target_range, node_range):
                    continue

                node_id = str(node.get("node_id") or f"{node_range[0]}-{node_range[1]}-{node.get('title', '')}")
                if node_id in seen:
                    continue
                seen.add(node_id)

                matched_nodes.append(
                    {
                        "node_id": str(node.get("node_id", "")),
                        "title": str(node.get("title", "未命名节点")).strip() or "未命名节点",
                        "summary": str(node.get("summary") or node.get("prefix_summary") or "").strip(),
                        "start_location": node_range[0],
                        "end_location": node_range[1],
                        "reason": str(item.get("reason", "结构树命中")).strip() or "结构树命中",
                    }
                )

                if len(matched_nodes) >= max_nodes:
                    return matched_nodes

        return matched_nodes

    def _parse_ranges(self, raw_text: str, max_ranges: int) -> List[Dict[str, Any]]:
        json_text = self._extract_json_text(raw_text)
        try:
            data = json.loads(json_text)
        except json.JSONDecodeError:
            return []

        if isinstance(data, dict):
            raw_ranges = data.get("ranges", [])
        elif isinstance(data, list):
            raw_ranges = data
        else:
            raw_ranges = []

        normalized_ranges = []
        for item in raw_ranges:
            if not isinstance(item, dict):
                continue
            start = item.get("start_location")
            end = item.get("end_location", start)
            try:
                start = int(start)
                end = int(end)
            except (TypeError, ValueError):
                continue

            if start <= 0 or end <= 0:
                continue
            if end < start:
                start, end = end, start

            normalized_ranges.append(
                {
                    "start_location": start,
                    "end_location": end,
                    "reason": str(item.get("reason", "结构树命中")).strip() or "结构树命中",
                }
            )

        return normalized_ranges[:max_ranges]

    def _fallback_ranges(
        self,
        question: str,
        structure_json: str,
        max_ranges: int,
    ) -> List[Dict[str, Any]]:
        try:
            structure = json.loads(structure_json)
        except json.JSONDecodeError:
            return []

        nodes = self._flatten_nodes(structure)
        scored_nodes = []
        for node in nodes:
            location_range = self._node_to_range(node)
            if not location_range:
                continue
            score = self._score_node(question, node)
            if score <= 0:
                continue
            scored_nodes.append((score, node, location_range))

        scored_nodes.sort(key=lambda item: item[0], reverse=True)

        fallback_ranges = []
        seen = set()
        for _, node, location_range in scored_nodes:
            dedupe_key = (location_range[0], location_range[1])
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            fallback_ranges.append(
                {
                    "start_location": location_range[0],
                    "end_location": location_range[1],
                    "reason": f"结构树回退命中：{node.get('title', '未命名节点')}",
                }
            )
            if len(fallback_ranges) >= max_ranges:
                break

        return fallback_ranges

    @staticmethod
    def _extract_json_text(raw_text: str) -> str:
        fenced_match = re.search(r"```(?:json)?\s*(.*?)\s*```", raw_text, flags=re.DOTALL | re.IGNORECASE)
        if fenced_match:
            return fenced_match.group(1).strip()

        object_start = raw_text.find("{")
        object_end = raw_text.rfind("}")
        if object_start != -1 and object_end != -1 and object_end > object_start:
            return raw_text[object_start:object_end + 1].strip()

        return raw_text.strip()

    @staticmethod
    def _flatten_nodes(nodes: Any) -> List[Dict[str, Any]]:
        if isinstance(nodes, dict):
            nodes = [nodes]

        flat_nodes = []
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            flat_nodes.append(node)
            flat_nodes.extend(PageIndexLocator._flatten_nodes(node.get("nodes", [])))
        return flat_nodes

    @staticmethod
    def _node_to_range(node: Dict[str, Any]) -> Tuple[int, int]:
        start_index = node.get("start_index")
        end_index = node.get("end_index")
        line_num = node.get("line_num")

        if start_index is not None:
            start_location = int(start_index)
            end_location = int(end_index if end_index is not None else start_index)
            return start_location, end_location

        if line_num is not None:
            line_location = int(line_num)
            return line_location, line_location

        return ()

    @staticmethod
    def _ranges_overlap(first_range: Tuple[int, int], second_range: Tuple[int, int]) -> bool:
        if not first_range or not second_range:
            return False
        return first_range[0] <= second_range[1] and second_range[0] <= first_range[1]

    @staticmethod
    def _score_node(question: str, node: Dict[str, Any]) -> int:
        question_text = "".join(question.lower().split())
        if not question_text:
            return 0

        node_text = " ".join(
            str(node.get(field, "")) for field in ("title", "summary", "prefix_summary")
        ).lower()
        node_text = "".join(node_text.split())
        if not node_text:
            return 0

        direct_match_bonus = len(question_text) * 2 if question_text in node_text else 0
        question_chars = {char for char in question_text if char.isalnum() or "\u4e00" <= char <= "\u9fff"}
        node_chars = {char for char in node_text if char.isalnum() or "\u4e00" <= char <= "\u9fff"}
        return direct_match_bonus + len(question_chars & node_chars)


# ================== 5. 完整流水线 ==================

class MultiDocumentRAG:
    def __init__(self, doc_folder: str, llm_model: Optional[str] = None, persist_dir: str = "./rag_store"):
        self.doc_folder = Path(doc_folder)
        self.llm_model = _resolve_default_llm_model(llm_model)
        self.pageindex_model = _prepare_pageindex_model(self.llm_model)
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)

        self.parser = DocumentParser()
        self.summarizer = Summarizer(llm_model=llm_model)
        self.vector_store = SummaryVectorStore(str(self.persist_dir / "chroma"))
        self.registry = DocumentRegistry(self.persist_dir / "document_registry.json")
        self.pageindex_source_dir = self.persist_dir / "pageindex_sources"
        self.pageindex_source_dir.mkdir(parents=True, exist_ok=True)
        self._sync_summary_vector_store()

        self.pageindex_client = PageIndexClient(
            workspace=str(self.persist_dir / "pageindex_workspace"),
            model=self.pageindex_model,
            retrieve_model=self.pageindex_model,
        )
        self.pageindex_locator = PageIndexLocator(self.pageindex_client, llm_model=llm_model)
        self.answer_llm = build_chat_llm(self.llm_model, temperature=0)

    def ingest_documents(self):
        """遍历文件夹，生成摘要索引和 PageIndex 索引。"""
        for file_path in sorted(self.doc_folder.iterdir()):
            if not file_path.is_file():
                continue

            suffix = file_path.suffix.lower()
            if suffix == ".pdf":
                pages = self.parser.parse_pdf(str(file_path))
            elif suffix in {".txt", ".md", ".markdown"}:
                pages = self.parser.parse_text(str(file_path))
            else:
                continue

            if not pages:
                print(f"警告: {file_path.name} 无有效内容，跳过")
                continue

            doc_id, source_hash = self._build_doc_id(file_path)
            existing_record = self.registry.get(doc_id)
            if self._can_reuse_index(existing_record, source_hash):
                self.vector_store.ensure_document_summary(
                    doc_id,
                    existing_record.get("summary", ""),
                    self._build_summary_metadata(existing_record),
                )
                print(f"已跳过已入库文档: {doc_id}")
                continue
            if existing_record:
                print(f"检测到文档预处理规则已更新，重新构建索引: {doc_id}")

            summary = self.summarizer.summarize_document(pages, file_path.stem)
            pageindex_source_path, pageindex_mode, location_unit = self._prepare_pageindex_source(file_path, doc_id)
            pageindex_doc_id = self.pageindex_client.index(str(pageindex_source_path), mode=pageindex_mode)

            record = {
                "doc_id": doc_id,
                "source_path": str(file_path.resolve()),
                "summary_store_id": doc_id,
                "pageindex_doc_id": pageindex_doc_id,
                "pageindex_source_path": str(pageindex_source_path.resolve()),
                "pageindex_mode": pageindex_mode,
                "title": file_path.stem,
                "total_pages": len(pages),
                "source_type": suffix.lstrip("."),
                "location_unit": location_unit,
                "source_hash": source_hash,
                "pageindex_source_version": PAGEINDEX_SOURCE_VERSION,
                "summary": summary,
                "ingested_at": datetime.now().isoformat(timespec="seconds"),
            }
            self.registry.register(record)

            self.vector_store.add_document_summary(doc_id, summary, self._build_summary_metadata(record))
            print(f"已入库文档: {doc_id}，摘要: {summary[:100]}...")

    def remove_document(self, doc_id: str) -> Dict[str, Any]:
        record = self.registry.get(doc_id)
        if not record:
            return {}

        self.vector_store.delete_document_summary(doc_id)
        self.registry.remove(doc_id)
        self._remove_managed_file(record.get("source_path", ""), self.doc_folder)
        self._remove_managed_file(record.get("pageindex_source_path", ""), self.pageindex_source_dir)
        self._remove_pageindex_workspace_entry(record.get("pageindex_doc_id", ""))
        return record

    def query(
        self,
        question: str,
        top_k_docs: int = 5,
        context_pages: int = 1,
        max_ranges_per_doc: int = 2,
    ) -> str:
        return self.query_with_trace(
            question,
            top_k_docs=top_k_docs,
            context_pages=context_pages,
            max_ranges_per_doc=max_ranges_per_doc,
        )["answer"]

    def query_with_trace(
        self,
        question: str,
        top_k_docs: int = 5,
        context_pages: int = 1,
        max_ranges_per_doc: int = 2,
    ) -> Dict[str, Any]:
        """
        查询步骤：
        1. 用摘要向量库召回候选文档。
        2. 对每个候选文档读取 PageIndex 结构树，并选择相关定位范围。
        3. 通过 PageIndex 获取少量高相关内容。
        4. 将局部上下文交给 LLM 生成答案。
        """
        doc_results = self.vector_store.search_documents_by_query(question, k=top_k_docs)
        if not doc_results:
            return {
                "question": question,
                "answer": "未找到相关文档。",
                "candidates": [],
                "matched_documents": [],
            }

        contexts = []
        candidates = []
        matched_documents = []

        for doc_document, score in doc_results:
            doc_id = doc_document.metadata.get("doc_id")
            if not doc_id:
                continue

            record = self.registry.get(doc_id)
            if not record:
                continue

            candidate_entry = self._build_candidate_entry(record, doc_document, score)
            candidates.append(candidate_entry)

            pageindex_doc_id = record.get("pageindex_doc_id")
            if not pageindex_doc_id:
                matched_documents.append(
                    {
                        **candidate_entry,
                        "matched_ranges": [],
                        "matched_nodes": [],
                    }
                )
                continue

            structure_json = self.pageindex_client.get_document_structure(pageindex_doc_id)
            ranges = self.pageindex_locator.locate_relevant_ranges_from_structure(
                question,
                structure_json,
                max_ranges=max_ranges_per_doc,
            )
            matched_nodes = self.pageindex_locator.extract_matching_nodes(structure_json, ranges)

            matched_documents.append(
                {
                    **candidate_entry,
                    "matched_ranges": self._serialize_ranges(record, ranges),
                    "matched_nodes": self._serialize_matched_nodes(record, matched_nodes),
                }
            )

            if not ranges:
                continue

            contexts.extend(self._build_doc_contexts(record, ranges, padding=context_pages))

        if not contexts:
            return {
                "question": question,
                "answer": "在候选文档中未能通过 PageIndex 定位到相关内容。",
                "candidates": candidates,
                "matched_documents": matched_documents,
            }

        combined_context = "\n\n---\n\n".join(contexts)
        answer_prompt = PromptTemplate(
            template=(
                "请根据以下从候选文档中精定位得到的内容回答用户问题。"
                "只能基于提供的内容作答，不要编造。"
                "如果信息不足，请明确说明缺失信息。"
                "\n\n问题：{question}"
                "\n\n文档内容：\n{context}"
                "\n\n请在答案最后追加一行“参考来源：”，列出用到的文档名和定位范围。"
                "\n\n答案："
            ),
            input_variables=["question", "context"],
        )
        chain = answer_prompt | self.answer_llm
        answer = chain.invoke({"question": question, "context": combined_context}).content
        return {
            "question": question,
            "answer": answer,
            "candidates": candidates,
            "matched_documents": matched_documents,
        }

    @staticmethod
    def _build_candidate_entry(record: Dict[str, Any], doc_document: Document, score: float) -> Dict[str, Any]:
        return {
            "doc_id": record.get("doc_id") or doc_document.metadata.get("doc_id") or "",
            "title": record.get("title") or doc_document.metadata.get("title") or "未命名文档",
            "score": round(float(score), 2),
            "summary": record.get("summary") or doc_document.page_content,
            "pageindex_doc_id": record.get("pageindex_doc_id", ""),
        }

    def _serialize_ranges(self, record: Dict[str, Any], ranges: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        location_unit = record.get("location_unit", "page")
        serialized_ranges = []
        for item in ranges:
            start_location = int(item.get("start_location", 0))
            end_location = int(item.get("end_location", start_location))
            serialized_ranges.append(
                {
                    "start_location": start_location,
                    "end_location": end_location,
                    "display_range": self._format_display_range(start_location, end_location, location_unit),
                    "reason": str(item.get("reason", "结构树命中")).strip() or "结构树命中",
                }
            )
        return serialized_ranges

    def _serialize_matched_nodes(self, record: Dict[str, Any], nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        location_unit = record.get("location_unit", "page")
        serialized_nodes = []
        for node in nodes:
            start_location = int(node.get("start_location", 0))
            end_location = int(node.get("end_location", start_location))
            serialized_nodes.append(
                {
                    "node_id": node.get("node_id", ""),
                    "title": node.get("title", "未命名节点"),
                    "summary": node.get("summary", ""),
                    "reason": node.get("reason", "结构树命中"),
                    "start_location": start_location,
                    "end_location": end_location,
                    "display_range": self._format_display_range(start_location, end_location, location_unit),
                }
            )
        return serialized_nodes

    def _build_doc_id(self, file_path: Path) -> Tuple[str, str]:
        source_hash = self._hash_file(file_path)
        safe_stem = re.sub(r"[^0-9a-zA-Z]+", "_", file_path.stem).strip("_").lower() or "doc"
        return f"{safe_stem}_{source_hash[:12]}", source_hash

    @staticmethod
    def _hash_file(file_path: Path) -> str:
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hasher.update(chunk)
        return hasher.hexdigest()

    def _can_reuse_index(self, record: Dict[str, Any], source_hash: str) -> bool:
        if not record:
            return False

        if record.get("source_hash") != source_hash:
            return False

        if record.get("pageindex_source_version") != PAGEINDEX_SOURCE_VERSION:
            return False

        pageindex_doc_id = record.get("pageindex_doc_id")
        if not pageindex_doc_id:
            return False

        pageindex_doc_path = self.persist_dir / "pageindex_workspace" / f"{pageindex_doc_id}.json"
        return pageindex_doc_path.exists()

    def _sync_summary_vector_store(self) -> None:
        for record in self.registry.records.values():
            doc_id = record.get("doc_id", "")
            summary = record.get("summary", "")
            if not doc_id or not summary:
                continue
            self.vector_store.ensure_document_summary(doc_id, summary, self._build_summary_metadata(record))

    def _remove_managed_file(self, raw_path: str, root: Path) -> None:
        if not raw_path:
            return

        try:
            candidate = Path(raw_path).expanduser().resolve()
            managed_root = root.resolve()
        except OSError:
            return

        if not candidate.is_relative_to(managed_root) or not candidate.is_file():
            return

        try:
            candidate.unlink()
        except OSError:
            pass

    def _remove_pageindex_workspace_entry(self, pageindex_doc_id: str) -> None:
        if not pageindex_doc_id:
            return

        workspace_dir = self.persist_dir / "pageindex_workspace"
        document_path = workspace_dir / f"{pageindex_doc_id}.json"
        meta_path = workspace_dir / "_meta.json"

        if document_path.exists():
            try:
                document_path.unlink()
            except OSError:
                pass

        if meta_path.exists():
            try:
                with meta_path.open("r", encoding="utf-8") as handle:
                    meta = json.load(handle)
            except (OSError, json.JSONDecodeError):
                meta = None

            if isinstance(meta, dict) and pageindex_doc_id in meta:
                meta.pop(pageindex_doc_id, None)
                try:
                    with meta_path.open("w", encoding="utf-8") as handle:
                        json.dump(meta, handle, ensure_ascii=False, indent=2)
                except OSError:
                    pass

        self.pageindex_client.documents.pop(pageindex_doc_id, None)

    @staticmethod
    def _build_summary_metadata(record: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "source": record.get("source_path", ""),
            "doc_id": record.get("doc_id", ""),
            "pageindex_doc_id": record.get("pageindex_doc_id", ""),
            "title": record.get("title", ""),
            "total_pages": record.get("total_pages", 0),
            "source_type": record.get("source_type", ""),
            "location_unit": record.get("location_unit", "line"),
        }

    @staticmethod
    def _convert_txt_to_markdown(raw_text: str, fallback_title: str) -> str:
        lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").split("\n")
        markdown_lines: List[str] = []
        title_written = False

        for index, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                markdown_lines.append("")
                continue

            if not title_written:
                markdown_lines.append(f"# {stripped or fallback_title}")
                title_written = True
                continue

            heading_level, heading_text = MultiDocumentRAG._promote_plaintext_heading(stripped, lines, index)
            if heading_level:
                markdown_lines.append(f"{'#' * heading_level} {heading_text}")
            else:
                markdown_lines.append(stripped)

        if not title_written:
            markdown_lines.append(f"# {fallback_title}")

        return "\n".join(markdown_lines).strip() + "\n"

    @staticmethod
    def _promote_plaintext_heading(line: str, all_lines: List[str], index: int) -> Tuple[int, str]:
        normalized = line.strip()

        chinese_section_match = re.match(r"^([一二三四五六七八九十百千]+)[、.．]\s*(.+)$", normalized)
        if chinese_section_match:
            return 2, chinese_section_match.group(2).strip()

        numeric_section_match = re.match(r"^(\d+)[、.．)]\s*(.+)$", normalized)
        if numeric_section_match:
            return 3, numeric_section_match.group(2).strip()

        previous_non_empty = ""
        for previous_line in reversed(all_lines[:index]):
            if previous_line.strip():
                previous_non_empty = previous_line.strip()
                break

        next_non_empty = ""
        for next_line in all_lines[index + 1:]:
            if next_line.strip():
                next_non_empty = next_line.strip()
                break

        is_short_standalone_heading = (
            len(normalized) <= 20
            and "：" not in normalized
            and ":" not in normalized
            and not re.search(r"[。！？?!]", normalized)
            and not normalized.startswith(("-", "*", "└", "│"))
            and previous_non_empty != normalized
            and next_non_empty
        )
        if is_short_standalone_heading:
            return 2, normalized

        return 0, ""

    def _prepare_pageindex_source(self, file_path: Path, doc_id: str) -> Tuple[Path, str, str]:
        suffix = file_path.suffix.lower()
        if suffix == ".pdf":
            return file_path, "pdf", "page"

        raw_text = file_path.read_text(encoding="utf-8")
        if suffix == ".txt":
            markdown_text = self._convert_txt_to_markdown(raw_text, fallback_title=file_path.stem)
        else:
            has_heading = bool(re.search(r"^\s*#{1,6}\s+", raw_text, flags=re.MULTILINE))
            markdown_text = raw_text if has_heading else f"# {file_path.stem}\n\n{raw_text.strip()}\n"

        pageindex_source_path = self.pageindex_source_dir / f"{doc_id}.md"
        with open(pageindex_source_path, "w", encoding="utf-8") as f:
            f.write(markdown_text)
        return pageindex_source_path, "md", "line"

    def _build_doc_contexts(
        self,
        record: Dict[str, Any],
        ranges: List[Dict[str, Any]],
        padding: int,
    ) -> List[str]:
        contexts = []
        pageindex_doc_id = record["pageindex_doc_id"]
        location_unit = record.get("location_unit", "page")

        for item in ranges:
            start_location, end_location = self._expand_range(
                item["start_location"],
                item["end_location"],
                padding,
                location_unit,
            )
            location_expr = self._format_range_expression(start_location, end_location)
            raw_content = self.pageindex_client.get_page_content(pageindex_doc_id, location_expr)

            try:
                page_items = json.loads(raw_content)
            except json.JSONDecodeError:
                continue

            if isinstance(page_items, dict) and page_items.get("error"):
                continue
            if not isinstance(page_items, list) or not page_items:
                continue

            snippet_parts = []
            for page_item in page_items:
                content = str(page_item.get("content", "")).strip()
                location = page_item.get("page")
                if not content or location is None:
                    continue
                snippet_parts.append(
                    f"--- {self._location_label(location_unit)} {location} ---\n{content}"
                )

            if not snippet_parts:
                continue

            contexts.append(
                f"【文档 {record.get('title', record['doc_id'])}】\n"
                f"定位范围: {self._format_display_range(start_location, end_location, location_unit)}\n"
                f"定位原因: {item.get('reason', '结构树命中')}\n"
                f"内容:\n{"\n\n".join(snippet_parts)}"
            )

        return contexts

    @staticmethod
    def _expand_range(start_location: int, end_location: int, padding: int, location_unit: str) -> Tuple[int, int]:
        if location_unit != "page" or padding <= 0:
            return start_location, end_location
        return max(1, start_location - padding), max(1, end_location + padding)

    @staticmethod
    def _format_range_expression(start_location: int, end_location: int) -> str:
        if start_location == end_location:
            return str(start_location)
        return f"{start_location}-{end_location}"

    @staticmethod
    def _format_display_range(start_location: int, end_location: int, location_unit: str) -> str:
        label = MultiDocumentRAG._location_label(location_unit)
        if start_location == end_location:
            return f"{label} {start_location}"
        return f"{label} {start_location}-{end_location}"

    @staticmethod
    def _location_label(location_unit: str) -> str:
        return "页码" if location_unit == "page" else "行号"


# ================== 6. 使用示例 ==================

if __name__ == "__main__":
    rag = MultiDocumentRAG(doc_folder="./test_docs", persist_dir="./rag_store")
    rag.ingest_documents()

    question = "谁能召唤亡灵？"
    answer = rag.query(question, top_k_docs=5, context_pages=1)
    print("最终答案:", answer)