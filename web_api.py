from __future__ import annotations

import json
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from main import MultiDocumentRAG


BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploaded_docs"
PERSIST_DIR = BASE_DIR / "rag_store"
PAGEINDEX_WORKSPACE_DIR = PERSIST_DIR / "pageindex_workspace"
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
ALLOWED_EXTENSIONS = {".pdf", ".txt", ".md", ".markdown"}


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, description="用户问题")
    top_k_docs: int = Field(default=5, ge=1, le=10)
    context_pages: int = Field(default=1, ge=0, le=5)
    max_ranges_per_doc: int = Field(default=2, ge=1, le=5)


class RAGPortalService:
    def __init__(self, doc_folder: Path, persist_dir: Path):
        self.doc_folder = doc_folder
        self.persist_dir = persist_dir
        self.doc_folder.mkdir(parents=True, exist_ok=True)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.rag = MultiDocumentRAG(doc_folder=str(self.doc_folder), persist_dir=str(self.persist_dir))

    def list_documents(self) -> List[Dict[str, Any]]:
        with self._lock:
            records = list(self.rag.registry.records.values())

        records.sort(key=lambda item: item.get("ingested_at", ""), reverse=True)
        return [self._serialize_record(record) for record in records]

    def upload_document(self, upload: UploadFile) -> Dict[str, Any]:
        filename = self._normalize_filename(upload.filename or "document")
        suffix = Path(filename).suffix.lower()
        if suffix not in ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=400, detail=f"暂不支持的文件类型: {suffix or 'unknown'}")

        destination = self._reserve_destination(filename)
        try:
            with destination.open("wb") as handle:
                shutil.copyfileobj(upload.file, handle)
        finally:
            upload.file.close()

        with self._lock:
            self.rag.ingest_documents()
            doc_id, _ = self.rag._build_doc_id(destination)
            record = self.rag.registry.get(doc_id)

        if not record:
            raise HTTPException(status_code=500, detail="文档上传成功，但解析结果未写入注册表。")

        return self._serialize_record(record)

    def get_document_detail(self, doc_id: str) -> Dict[str, Any]:
        with self._lock:
            record = self.rag.registry.get(doc_id)
            if not record:
                raise HTTPException(status_code=404, detail="未找到对应文档。")

            pageindex_doc_id = record.get("pageindex_doc_id", "")
            structure = self._json_loads(self.rag.pageindex_client.get_document_structure(pageindex_doc_id), [])
            pageindex_document = self._load_pageindex_document(pageindex_doc_id)
            summary_entry = self.rag.vector_store.get_document_summary(doc_id)

        source_markdown = ""
        source_path = Path(record.get("pageindex_source_path", ""))
        if source_path.exists():
            source_markdown = source_path.read_text(encoding="utf-8")

        return {
            "record": self._serialize_record(record),
            "summary_entry": summary_entry,
            "pageindex_doc_id": pageindex_doc_id,
            "pageindex_structure": structure,
            "pageindex_node_count": self._count_nodes(structure),
            "pageindex_document": pageindex_document,
            "pageindex_source_markdown": source_markdown,
        }

    def delete_document(self, doc_id: str) -> Dict[str, Any]:
        with self._lock:
            record = self.rag.remove_document(doc_id)

        if not record:
            raise HTTPException(status_code=404, detail="未找到对应文档。")

        return self._serialize_record(record)

    def query(self, request: QueryRequest) -> Dict[str, Any]:
        with self._lock:
            result = self.rag.query_with_trace(
                request.question,
                top_k_docs=request.top_k_docs,
                context_pages=request.context_pages,
                max_ranges_per_doc=request.max_ranges_per_doc,
            )
        return result

    def _reserve_destination(self, filename: str) -> Path:
        target = self.doc_folder / filename
        if not target.exists():
            return target

        stem = target.stem
        suffix = target.suffix
        index = 1
        while True:
            candidate = self.doc_folder / f"{stem}-{index}{suffix}"
            if not candidate.exists():
                return candidate
            index += 1

    @staticmethod
    def _normalize_filename(filename: str) -> str:
        raw_name = Path(filename.replace("\\", "/")).name
        raw_suffix = Path(raw_name).suffix
        raw_stem = raw_name[: -len(raw_suffix)] if raw_suffix else raw_name

        cleaned_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_stem)
        cleaned_stem = re.sub(r"\s+", " ", cleaned_stem).strip(" .") or "document"
        cleaned_suffix = re.sub(r"[^0-9A-Za-z.]+", "", raw_suffix).lower()
        return f"{cleaned_stem}{cleaned_suffix}"

    @staticmethod
    def _serialize_record(record: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "doc_id": record.get("doc_id", ""),
            "title": record.get("title", ""),
            "summary": record.get("summary", ""),
            "source_type": record.get("source_type", ""),
            "source_path": record.get("source_path", ""),
            "total_pages": record.get("total_pages", 0),
            "location_unit": record.get("location_unit", "line"),
            "ingested_at": record.get("ingested_at", ""),
            "pageindex_doc_id": record.get("pageindex_doc_id", ""),
            "pageindex_source_path": record.get("pageindex_source_path", ""),
        }

    @staticmethod
    def _json_loads(raw_text: str, fallback: Any) -> Any:
        try:
            return json.loads(raw_text)
        except (TypeError, json.JSONDecodeError):
            return fallback

    @staticmethod
    def _count_nodes(nodes: Any) -> int:
        if isinstance(nodes, dict):
            nodes = [nodes]

        total = 0
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            total += 1
            total += RAGPortalService._count_nodes(node.get("nodes", []))
        return total

    def _load_pageindex_document(self, pageindex_doc_id: str) -> Dict[str, Any]:
        if not pageindex_doc_id:
            return {}
        path = PAGEINDEX_WORKSPACE_DIR / f"{pageindex_doc_id}.json"
        if not path.exists():
            return {}
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}


service = RAGPortalService(doc_folder=UPLOAD_DIR, persist_dir=PERSIST_DIR)

app = FastAPI(title="myRag Web API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health_check() -> Dict[str, str]:
    return {"status": "ok"}


@app.get("/api/documents")
def list_documents() -> Dict[str, Any]:
    return {"documents": service.list_documents()}


@app.post("/api/documents/upload")
def upload_document(file: UploadFile = File(...)) -> Dict[str, Any]:
    document = service.upload_document(file)
    return {"message": "文档上传并解析成功。", "document": document}


@app.get("/api/documents/{doc_id}")
def get_document_detail(doc_id: str) -> Dict[str, Any]:
    return service.get_document_detail(doc_id)


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str) -> Dict[str, Any]:
    document = service.delete_document(doc_id)
    return {"message": "文档已删除。", "document": document}


@app.post("/api/query")
def query_documents(request: QueryRequest) -> Dict[str, Any]:
    return service.query(request)


if FRONTEND_DIST_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")