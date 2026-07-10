"""
shared/kb/retriever.py
───────────────────────
RAGRetriever — runs vector search across Qdrant collections and formats
the results as a structured context block for the LLM.

Key responsibilities:
  • Resolve embedding model and API key from agent config.
  • Detect collection vector dimension and probe correct embedding model.
  • Deduplicate hits when multiple embedding models are tried for 1536-dim cols.
  • Format results as an LLM-readable context block.
  • Surface retrieval errors without crashing the pipeline.
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage
from langchain_openai import OpenAIEmbeddings
from qdrant_client import QdrantClient

from multiagents.core.logger import get_logger

logger = get_logger("shared.kb.retriever")

# ── Module-level Qdrant client (single connection pool for all agents) ─────────
_QDRANT_URL = os.getenv("QDRANT_URL") or os.getenv("QDRANT_SERVICE_URL")
if not _QDRANT_URL:
    raise RuntimeError("QDRANT_URL environment variable is not set.")

_qdrant_client = QdrantClient(url=_QDRANT_URL, timeout=30, check_compatibility=False)

# Similarity threshold — results below this score are dropped.
try:
    _MIN_SIMILARITY = float(os.getenv("KB_MIN_SIMILARITY_THRESHOLD", "0.0"))
except ValueError:
    _MIN_SIMILARITY = 0.0

# Dimension → candidate embedding model names (tried in order).
_DIM_TO_MODELS: Dict[int, List[str]] = {
    3072: ["text-embedding-3-large"],
    1536: ["text-embedding-ada-002", "text-embedding-3-small"],
}


class RAGRetriever:
    """
    Retrieval-augmented generation node.

    Parameters
    ----------
    agent_config : AgentConfig | dict
        Used to resolve embedding provider/model/key.
    qdrant_client : QdrantClient | None
        Injected for testing; defaults to the module-level shared client.
    top_k : int
        Maximum number of candidates to return per query per collection.
    """

    def __init__(
        self,
        agent_config: Any,
        qdrant_client: Optional[QdrantClient] = None,
        top_k: int = 20,
    ) -> None:
        self._config         = agent_config
        self._client         = qdrant_client or _qdrant_client
        self._top_k          = top_k
        self._embeddings_cache: Dict[str, OpenAIEmbeddings] = {}

    # ── Public ────────────────────────────────────────────────────────────────

    def retrieve(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """
        LangGraph node — execute retrieval and attach results to state.

        Returns keys:
          ``messages`` (appended context block),
          ``kb_results``, ``kb_found``,
          optionally ``kb_errors``, ``_embedding_cfg``, ``_embeddings_cache``.
        """
        logger.info("===== RAGRetriever START =====")

        router_collections = state.get("collections") or []
        queries            = state.get("kb_queries") or []

        if not router_collections:
            logger.warning("[RAGRetriever] no collections — skipping.")
            return {"messages": state.get("messages", []), "kb_results": {}, "kb_found": False}

        if not queries:
            queries = self._fallback_queries(state)
            if not queries:
                logger.info("[RAGRetriever] no queries and no fallback — skipping.")
                return {"messages": state.get("messages", []), "kb_results": {}, "kb_found": False}

        embedding_cfg = self._resolve_embedding_cfg()
        collection_hints = self._build_collection_hints()

        all_results: Dict[str, Any]        = {}
        all_errors:  List[Dict[str, Any]]  = []

        for idx, query_obj in enumerate(queries, 1):
            search_text = query_obj.search_text
            logger.info("[RAGRetriever] query #%d: '%s'", idx, search_text[:120])

            results, errors = self._search(
                query=search_text,
                collections=router_collections,
                embedding_cfg=embedding_cfg,
                collection_hints=collection_hints,
            )
            all_errors.extend(errors)

            has_candidates = self._has_candidates(results)
            all_results[search_text] = {
                "results":        results if has_candidates else [],
                "has_candidates": has_candidates,
            }
            if not has_candidates:
                logger.warning("[RAGRetriever] no viable candidates for query #%d", idx)

        context_block = self._format_context(all_results)
        found_any     = any(v.get("has_candidates") for v in all_results.values())

        updates: Dict[str, Any] = {
            "messages":   state.get("messages", []) + [AIMessage(content=context_block)],
            "kb_results": all_results,
            "kb_found":   found_any,
        }
        if all_errors:
            updates["kb_errors"] = all_errors
            logger.error("[RAGRetriever] %d retrieval error(s)", len(all_errors))

        logger.info("===== RAGRetriever END   found=%s =====", found_any)
        return updates

    def as_node(self) -> Callable:
        return self.retrieve

    # ── Private: search ────────────────────────────────────────────────────────

    def _search(
        self,
        query: str,
        collections: List[str],
        embedding_cfg: Dict[str, Any],
        collection_hints: Dict[str, str],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        results: List[Dict[str, Any]] = []
        errors:  List[Dict[str, Any]] = []

        for collection in collections:
            try:
                col_results, col_errors = self._search_collection(
                    query, collection, embedding_cfg, collection_hints
                )
                results.extend(col_results)
                errors.extend(col_errors)
            except Exception as exc:
                errors.append({"collection": collection, "error_type": "unexpected", "message": str(exc)})
                logger.exception("[RAGRetriever] unexpected error collection=%s", collection)

        results.sort(key=lambda r: r["metadata"].get("similarity", 0), reverse=True)
        return results, errors

    def _search_collection(
        self,
        query: str,
        collection: str,
        embedding_cfg: Dict[str, Any],
        collection_hints: Dict[str, str],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        errors: List[Dict[str, Any]] = []

        # Resolve vector dimension.
        try:
            vector_dim = self._get_vector_dim(collection)
        except Exception as exc:
            err = {"collection": collection, "error_type": "metadata_unavailable", "message": str(exc)}
            errors.append(err)
            logger.error("[RAGRetriever] cannot read dim collection=%s: %s", collection, exc)
            return [], errors

        candidate_models = list(_DIM_TO_MODELS.get(vector_dim, []))
        if not candidate_models:
            errors.append({"collection": collection, "error_type": "unsupported_dim", "vector_dim": vector_dim})
            return [], errors

        # Prefer hinted model when known.
        hinted = (collection_hints.get(collection) or "").strip()
        if hinted in candidate_models:
            candidate_models = [hinted] + [m for m in candidate_models if m != hinted]

        all_hits  = []
        model_err = []

        for model_name in candidate_models:
            try:
                embeddings = self._get_embeddings(model_name, embedding_cfg["api_key"])
                vector     = embeddings.embed_query(query)
                response   = self._client.query_points(
                    collection_name=collection,
                    query=vector,
                    limit=self._top_k,
                    with_payload=True,
                )
                hits = response.points if hasattr(response, "points") else []
                all_hits.extend(hits)
                logger.info("[RAGRetriever] collection=%s model=%s hits=%d", collection, model_name, len(hits))
            except Exception as exc:
                model_err.append(f"{model_name}: {exc}")

        if not all_hits and model_err:
            err = {"collection": collection, "error_type": "vector_search_failed",
                   "models_tried": candidate_models, "message": "; ".join(model_err)}
            errors.append(err)
            logger.error("[RAGRetriever] all models failed collection=%s: %s", collection, "; ".join(model_err))
            return [], errors

        # Deduplicate by point id, keep highest score.
        best: Dict[str, Any] = {}
        for hit in all_hits:
            pid = str(getattr(hit, "id", ""))
            if pid not in best or float(hit.score) > float(best[pid].score):
                best[pid] = hit

        deduped = sorted(best.values(), key=lambda h: float(h.score), reverse=True)[: self._top_k]

        formatted = []
        for hit in deduped:
            similarity = round(float(hit.score), 4)
            payload    = hit.payload or {}
            formatted.append({
                "content":  payload.get("text", ""),
                "metadata": {
                    "collection": collection,
                    "similarity": similarity,
                    "point_id":   str(getattr(hit, "id", "")),
                    "vector_dim": vector_dim,
                    "attributes": payload.get("attributes", {}),
                    "source_metadata": payload.get("metadata", {}),
                    **payload,
                },
            })

        return formatted, errors

    # ── Private: helpers ──────────────────────────────────────────────────────

    def _get_vector_dim(self, collection: str) -> int:
        info   = self._client.get_collection(collection)
        config = info.config.params.vectors
        if hasattr(config, "size"):
            return int(config.size)
        if isinstance(config, dict) and config:
            first = next(iter(config.values()))
            return int(getattr(first, "size", 0))
        raise ValueError(f"Cannot determine vector dim for '{collection}'")

    def _get_embeddings(self, model_name: str, api_key: str) -> OpenAIEmbeddings:
        if model_name not in self._embeddings_cache:
            self._embeddings_cache[model_name] = OpenAIEmbeddings(
                model=model_name, openai_api_key=api_key
            )
        return self._embeddings_cache[model_name]

    def _has_candidates(self, results: List[Dict[str, Any]]) -> bool:
        if not results:
            return False
        threshold = max(0.0, _MIN_SIMILARITY)
        return any(
            float(r.get("metadata", {}).get("similarity", 0)) >= threshold
            for r in results
        ) if threshold > 0 else bool(results)

    def _format_context(self, all_results: Dict[str, Any]) -> str:
        lines = ["=== KNOWLEDGE BASE RESULTS ===\n"]
        for query_text, data in all_results.items():
            has_candidates = data.get("has_candidates", False)
            results_list   = data.get("results", [])
            lines.append(f"\n📝 Query: {query_text}")
            lines.append(f"Candidates available: {has_candidates} ({len(results_list)} total)")
            lines.append("")
            if results_list and has_candidates:
                for i, r in enumerate(results_list, 1):
                    sim   = r["metadata"].get("similarity", "N/A")
                    attrs = r["metadata"].get("attributes", {}).get("key_values", {})
                    lines.append(f"  Candidate {i} (similarity={sim}):")
                    if attrs:
                        for k, v in attrs.items():
                            lines.append(f"    {k}: {v}")
                    else:
                        content = (r.get("content") or "").strip().replace("\n", " ")
                        if content:
                            lines.append(f"    Snippet: {content[:300]}{'…' if len(content)>300 else ''}")
                    lines.append("")
            else:
                lines.append("  ❌ No candidates found\n")
        lines.append("=== END KB RESULTS ===")
        return "\n".join(lines)

    def _resolve_embedding_cfg(self) -> Dict[str, str]:
        """Resolve embedding model and API key from agent config."""
        config = self._config
        if isinstance(config, dict):
            provider   = str(config.get("embedding_provider", "")).strip().lower()
            model      = str(config.get("embedding_model", "")).strip()
            api_key    = config.get("embedding_api_key")
            llm_key    = config.get("llm_api_key")
        else:
            provider   = str(getattr(config, "embedding_provider", "")).strip().lower()
            model      = str(getattr(config, "embedding_model", "")).strip()
            api_key    = getattr(config, "embedding_api_key", None)
            llm_key    = getattr(config, "llm_api_key", None)

        if not model:
            model = os.getenv("KB_EMBEDDING_MODEL", "text-embedding-3-large")
        if not api_key:
            api_key = llm_key or os.getenv("KB_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise ValueError(
                "Embedding API key missing. Set embedding_api_key in config or KB_OPENAI_API_KEY env var."
            )

        logger.info("[RAGRetriever] embedding model=%s", model)
        return {"model": model, "api_key": api_key}

    def _build_collection_hints(self) -> Dict[str, str]:
        """Build {collection_name: embedding_model} from KB metadata."""
        hints: Dict[str, str] = {}
        config = self._config
        kb_items = (
            config.get("knowledge_bases") if isinstance(config, dict)
            else getattr(config, "knowledge_bases", [])
        ) or []
        for kb in kb_items:
            name = (kb.get("collection_name") if isinstance(kb, dict)
                    else getattr(kb, "collection_name", None))
            model = (kb.get("embedding_model") if isinstance(kb, dict)
                     else getattr(kb, "embedding_model", None))
            if name and model:
                hints[str(name)] = str(model)
        return hints

    def _fallback_queries(self, state: Dict[str, Any]) -> list:
        """Build a fallback query from the latest user message when planner returned nothing."""
        from models import ExtractedQuery
        parameters = state.get("parameters", {}) or {}
        text = str(parameters.get("user_query", "")).strip() if isinstance(parameters, dict) else ""
        if not text:
            messages = state.get("messages", [])
            if messages:
                text = (getattr(messages[-1], "content", "") or "").strip()
        if not text:
            return []
        return [ExtractedQuery(search_text=text, reasoning="Fallback from state.")]

