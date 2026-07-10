"""
shared/kb/extractor.py
───────────────────────
LLMExtractor — extracts structured data from KB retrieval candidates.

After RAGRetriever populates kb_results, this node asks the LLM to
perform exact-match extraction, returning structured JSON that is merged
back into state.parameters so downstream tools receive enriched inputs.

Design rules:
  • If LLM returns plain text (not JSON) → store as direct answer, skip ReAct.
  • If LLM returns empty structured output but candidates exist → run a relaxed
    synthesis pass before giving up.
  • All JSON parsing uses multiple fallback strategies — never hard-crashes.
  • Merge logic is topology-aware: knows about results arrays, mapping_json, etc.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from langchain_core.messages import SystemMessage, HumanMessage

from multiagents.core.logger import get_logger

logger = get_logger("shared.kb.extractor")


class LLMExtractor:
    """
    Extracts structured data from KB retrieval candidates using an LLM.

    Parameters
    ----------
    llm : BaseLanguageModel
    config : AgentConfig
    task : str
        Agent task string — embedded in the extraction prompt as context.
    """

    def __init__(self, llm: Any, config: Any, task: str) -> None:
        self._llm    = llm
        self._config = config
        self._task   = task

    # ── Public ────────────────────────────────────────────────────────────────

    def extract(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """
        LangGraph node — read kb_results from state, return enriched state.

        Returns keys:
          ``llm_extraction_results``, ``parameters``,
          optionally ``_skip_react``, ``response``.
        """
        logger.info("===== LLMExtractor START =====")

        kb_results = state.get("kb_results", {})
        parameters = state.get("parameters", {})

        if not kb_results:
            logger.info("[LLMExtractor] no KB results — skipping.")
            return state

        system_prompt = self._build_system_prompt()
        user_prompt   = self._build_user_prompt(kb_results, parameters)

        try:
            response = self._llm.invoke([
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ])
            raw = response.content if hasattr(response, "content") else str(response)
        except Exception as exc:
            logger.error("[LLMExtractor] LLM call failed: %s", exc)
            return {**state, "llm_extraction_results": {"error": str(exc)}}

        logger.debug("[LLMExtractor] raw LLM response:\n%s", raw[:1000])

        # Detect plain-text responses (not JSON) → return directly, skip ReAct.
        clean = raw.strip() if isinstance(raw, str) else str(raw).strip()
        if clean and not (clean.startswith("{") or clean.startswith("[") or clean.startswith("```")):
            logger.warning("[LLMExtractor] plain-text response — bypassing ReAct.")
            return {
                "llm_extraction_results": {"answer": clean, "_format": "text_fallback"},
                "_skip_react": True,
                "response":    clean,
            }

        # Parse JSON.
        try:
            parsed = _parse_json(raw)
        except ValueError as exc:
            logger.error("[LLMExtractor] JSON parse failed: %s", exc)
            return {**state, "llm_extraction_results": {"error": str(exc)}}

        if isinstance(parsed, list):
            parsed = {"results": parsed}

        # KB "not found" fast-path → skip ReAct.
        kb_fallback = "i could not find this in the selected knowledge base."
        if isinstance(parsed, dict):
            for key in ("result", "answer", "message", "output"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip().lower() == kb_fallback:
                    return {
                        "llm_extraction_results": parsed,
                        "parameters": _merge(parameters, parsed, self._task),
                        "_skip_react": True,
                        "response": val.strip(),
                    }

        # Relaxed synthesis when structured output is empty but candidates exist.
        if self._is_empty_structured(parsed) and self._has_candidates(kb_results):
            parsed = self._relaxed_synthesis(kb_results, parameters, parsed)

        updated_params = _merge(parameters, parsed, self._task)

        logger.info("===== LLMExtractor END =====")
        return {
            "llm_extraction_results": parsed,
            "parameters":             updated_params,
            "_extraction_completed":  True,
        }

    def as_node(self) -> Callable:
        return self.extract

    # ── Private: prompt builders ──────────────────────────────────────────────

    def _build_system_prompt(self) -> str:
        return (
            "You are an exact-match data extraction agent.\n\n"
            f"Your task: {self._task}\n\n"
            "CRITICAL RULES:\n"
            "1. Read each query carefully to understand what specific value is being searched for.\n"
            "2. Compare the query against ALL candidate attributes.\n"
            "3. Select ONLY the candidate where attributes match the query EXACTLY.\n"
            "4. If NO candidate matches exactly, DO NOT include that query in output.\n"
            "5. When multiple candidates exist, choose the one with HIGHEST similarity.\n"
            "6. For narrative-only candidates (no attributes), extract explicit mentions only.\n"
            "7. If any required ID is missing/empty in the candidate, EXCLUDE it.\n"
            "8. If the task references mapping_json, populate it with manufacturer mappings.\n"
            "9. Return empty results rather than fabricating data.\n\n"
            "OUTPUT: Valid JSON only."
        )

    def _build_user_prompt(
        self, kb_results: Dict[str, Any], parameters: Dict[str, Any]
    ) -> str:
        lines = ["# EXACT MATCH EXTRACTION\n", "## Input Data"]
        if parameters:
            lines.extend(["```json", json.dumps(parameters, indent=2), "```\n"])

        lines.append("## Extraction Goal")
        lines.append(
            "Use the candidate records below to construct the output JSON requested by the task. "
            "Preserve field names exactly as stated in the task (e.g. mapping_json). "
            "Do not hallucinate values."
        )
        lines.append("\n## KB Candidates")

        for query_text, data in kb_results.items():
            has_candidates = data.get("has_candidates", False)
            results_list   = data.get("results", [])
            lines.append(f"\n### Query: {query_text}")
            if not has_candidates or not results_list:
                lines.append("❌ No candidates — EXCLUDE from output\n")
                continue
            lines.append(f"Found {len(results_list)} candidates — find the EXACT match.\n")
            for i, result in enumerate(results_list, 1):
                meta   = result.get("metadata", {})
                sim    = meta.get("similarity", "N/A")
                attrs  = meta.get("attributes", {}).get("key_values", {})
                content = result.get("content") or meta.get("text", "")
                lines.append(f"**Candidate {i}** (similarity={sim})")
                if attrs:
                    for k, v in attrs.items():
                        lines.append(f"  {k}: {v}")
                else:
                    lines.append("  (No attributes)")
                    if content:
                        lines.append(f"  Snippet: {content.strip()[:1500]}")
                lines.append("")

        lines.extend([
            "## Output instructions",
            "- Match each query to the best candidate by exact attribute comparison.",
            "- Include mapping_json if the task asks for it.",
            "- Copy all IDs from the matched candidate.",
            "- Return valid JSON only.",
        ])
        return "\n".join(lines)

    # ── Private: synthesis + helpers ──────────────────────────────────────────

    def _relaxed_synthesis(
        self,
        kb_results: Dict[str, Any],
        parameters: Dict[str, Any],
        previous_parsed: Dict[str, Any],
    ) -> Dict[str, Any]:
        prompt = (
            "Use the KB candidates to answer the user query dynamically.\n"
            "Return VALID JSON only:\n"
            '{"answer": "<final user-facing answer>", "results": [<optional items>]}\n'
            "Rules: use only provided KB candidates. Do not return empty results "
            "when clear candidate info exists.\n\n"
            f"Task:\n{self._task}\n\n"
            f"Parameters:\n{json.dumps(parameters, ensure_ascii=False)}\n\n"
            f"KB candidates:\n{json.dumps(kb_results, ensure_ascii=False)}"
        )
        try:
            resp = self._llm.invoke([
                SystemMessage(content="You are a KB answer synthesiser. Output JSON only."),
                HumanMessage(content=prompt),
            ])
            raw  = resp.content if hasattr(resp, "content") else str(resp)
            parsed = _parse_json(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception as exc:
            logger.warning("[LLMExtractor] relaxed synthesis failed: %s", exc)
        return previous_parsed

    @staticmethod
    def _is_empty_structured(parsed: Any) -> bool:
        if not isinstance(parsed, dict):
            return False
        results = parsed.get("results")
        if isinstance(results, list) and len(results) == 0:
            return True
        mapping = parsed.get("mapping_json")
        if isinstance(mapping, list) and len(mapping) == 0:
            return True
        return False

    @staticmethod
    def _has_candidates(kb_results: Dict[str, Any]) -> bool:
        return isinstance(kb_results, dict) and any(
            (v or {}).get("has_candidates")
            for v in kb_results.values()
            if isinstance(v, dict)
        )


# ─────────────────────────────────────────────────────────────────────────────
# Module-level helpers (pure functions — no class state)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_json(text: str) -> Any:
    """Try multiple strategies to parse LLM JSON output."""
    clean = (text or "").strip()

    # Direct parse.
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        pass

    # Strip markdown fences.
    if "```json" in clean:
        clean = clean.split("```json", 1)[1]
    elif clean.startswith("```"):
        clean = clean.split("\n", 1)[1] if "\n" in clean else clean[3:]
    if "```" in clean:
        clean = clean.split("```")[0]
    clean = clean.strip()
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        pass

    # raw_decode from first { or [.
    decoder = json.JSONDecoder()
    for i, ch in enumerate(clean):
        if ch in ("{", "["):
            try:
                obj, _ = decoder.raw_decode(clean, i)
                return obj
            except json.JSONDecodeError:
                continue

    raise ValueError(f"Cannot parse JSON from: {text[:200]}")


def _merge(
    base: Dict[str, Any],
    llm_result: Dict[str, Any],
    task: str,
) -> Dict[str, Any]:
    """Intelligently merge LLM extraction result into base parameters."""
    if not llm_result or llm_result.get("error") or llm_result.get("parsing_failed"):
        updated = copy.deepcopy(base)
        updated["_llm_extraction_failed"] = llm_result
        return updated

    updated = copy.deepcopy(base)

    # results array
    if isinstance(llm_result.get("results"), list):
        updated = _merge_results_array(updated, llm_result["results"])

    # top-level parameter containers
    for top_key in ("INPUT_DATA", "texts", "parameters"):
        if isinstance(llm_result.get(top_key), dict):
            if isinstance(updated.get(top_key), dict):
                updated[top_key] = _deep_merge(updated[top_key], llm_result[top_key])
            else:
                updated[top_key] = llm_result[top_key]

    # known structured keys
    for key in ("updates", "mappings", "extracted_data", "matched_items", "mapping_json"):
        if key in llm_result:
            if key == "mapping_json":
                updated[key] = llm_result[key]
            else:
                updated = _deep_merge(updated, llm_result[key]) if isinstance(llm_result[key], dict) else updated

    # propagate extra top-level keys not already present
    skip = {"results", "updates", "mappings", "extracted_data", "matched_items",
            "mapping_json", "error", "parsing_failed"}
    for k, v in llm_result.items():
        if k not in skip and k not in updated:
            updated[k] = v

    updated.setdefault("_llm_metadata", {})["extraction_results"] = llm_result
    return updated


def _merge_results_array(base: Dict[str, Any], results: List[Any]) -> Dict[str, Any]:
    for key, value in base.items():
        if isinstance(value, dict):
            for nested_key, nested_val in value.items():
                if isinstance(nested_val, list) and nested_val:
                    base[key][nested_key] = _match_and_update_list(nested_val, results)
        elif isinstance(value, list) and value:
            base[key] = _match_and_update_list(value, results)
    return base


def _match_and_update_list(base_list: List[Any], results: List[Any]) -> List[Any]:
    updated = []
    for base_item in base_list:
        if not isinstance(base_item, dict):
            updated.append(base_item)
            continue
        matched = False
        for result in results:
            if not isinstance(result, dict):
                continue
            score = sum(1 for k in base_item if k in result and base_item[k] == result[k])
            if score >= 1:
                updated.append({**base_item, **result})
                matched = True
                break
        if not matched:
            updated.append(base_item)
    return updated


def _deep_merge(base: Dict[str, Any], updates: Any) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    if isinstance(updates, dict):
        for k, v in updates.items():
            if isinstance(result.get(k), dict) and isinstance(v, dict):
                result[k] = _deep_merge(result[k], v)
            else:
                result[k] = v
    return result

