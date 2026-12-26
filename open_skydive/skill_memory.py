"""Compact, thread-safe permanent skill memory for Pip on disk (LRU + byte-capped)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import difflib
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

DEFAULT_MAX_ENTRIES = 200
DEFAULT_MAX_BYTES = 128 * 1024  # 128 KB hard cap on disk.

_SAFE_URI_RE = re.compile(
    r"^(?:ms-settings:[a-z0-9-]+|https://[a-z0-9.-]+(?:/[^\s]*)?)$",
    re.IGNORECASE,
)
_WAKE_AND_FILLER_RE = re.compile(
    r"^(?:(?:hey|hi|hello|yo|okay|ok|alright|please|can\s+you|could\s+you|would\s+you)[,\s]+)*(?:pip[,\s:!-]+)?",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_WS_RE = re.compile(r"\s+")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "brief", "can", "do", "explain", "for", "get",
        "give", "how", "i", "in", "is", "it", "make", "me", "my", "of", "on",
        "one", "or", "pc", "please", "quick", "say", "sentence", "short",
        "tell", "the", "this", "to", "turn", "two", "use", "what", "when",
        "where", "who", "why", "with", "word", "words", "you", "your",
    }
)


def normalize_skill_key(text: str) -> str:
    """Normalize a voice/text goal into a compact canonical lookup key."""
    cleaned = (text or "").strip()
    cleaned = _WAKE_AND_FILLER_RE.sub("", cleaned).strip()
    cleaned = _NON_ALNUM_RE.sub(" ", cleaned.lower())
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned[:120]


def _content_tokens(key: str) -> set[str]:
    return {tok for tok in key.split() if len(tok) >= 2 and tok not in _STOPWORDS}


@dataclass(slots=True)
class LearnedSkill:
    """One compact permanently remembered action or factual answer."""

    key: str
    goal: str
    safe_uri: str = ""
    hint: str = ""
    answer: str = ""
    source: str = ""
    kind: str = "action"
    hits: int = 1
    updated_at: float = 0.0
    recipe: list[str] = field(default_factory=list)


class SkillMemory:
    """Thread-safe JSON skill cache enforcing entry count, byte cap, and secret scrubbing."""

    def __init__(
        self,
        path: Path,
        shield: Any = None,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self._path = Path(path)
        self._shield = shield
        self._max_entries = max(1, int(max_entries))
        self._max_bytes = max(256, int(max_bytes))
        self._lock = threading.Lock()
        self._entries: dict[str, LearnedSkill] = {}
        self._load_locked()

    def _redact(self, text: str) -> str:
        raw = (text or "").strip()
        if not raw or self._shield is None:
            return raw
        try:
            return str(self._shield.redact_text(raw) or "").strip()
        except Exception:
            return ""

    def _load_locked(self) -> None:
        if not self._path.is_file():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return
        if not isinstance(raw, list):
            return
        loaded: dict[str, LearnedSkill] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            key = normalize_skill_key(str(item.get("key") or item.get("goal") or ""))
            if not key:
                continue
            raw_uri = str(item.get("safe_uri") or "").strip()
            safe_uri = raw_uri if (raw_uri and _SAFE_URI_RE.match(raw_uri)) else ""
            kind = str(item.get("kind") or "action").strip().lower()
            if kind not in ("action", "fact"):
                kind = "action"
            try:
                hits = max(1, int(item.get("hits", 1)))
            except (TypeError, ValueError):
                hits = 1
            try:
                updated_at = float(item.get("updated_at", 0.0))
            except (TypeError, ValueError):
                updated_at = 0.0
            raw_recipe = item.get("recipe")
            recipe = (
                [str(s).strip()[:80] for s in raw_recipe if isinstance(s, str) and s.strip()][:5]
                if isinstance(raw_recipe, list)
                else []
            )
            loaded[key] = LearnedSkill(
                key=key,
                goal=str(item.get("goal") or key)[:140],
                safe_uri=safe_uri,
                hint=str(item.get("hint") or "")[:180],
                answer=str(item.get("answer") or "")[:280],
                source=str(item.get("source") or "")[:60],
                kind=kind,
                hits=hits,
                updated_at=updated_at,
                recipe=recipe,
            )
        self._entries = loaded

    def _serialize_and_evict_locked(self) -> bytes:
        ordered = sorted(self._entries.values(), key=lambda e: e.updated_at, reverse=True)
        ordered = ordered[: self._max_entries]
        while ordered:
            payload = json.dumps(
                [asdict(e) for e in ordered],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            if len(payload) <= self._max_bytes:
                self._entries = {e.key: e for e in ordered}
                return payload
            ordered.pop()
        self._entries = {}
        return b"[]"

    def _persist_locked(self) -> None:
        payload = self._serialize_and_evict_locked()
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp_path.write_bytes(payload)
            os.replace(tmp_path, self._path)
        except OSError:
            pass

    def _match_locked(self, key: str, *, kind: str | None = None) -> LearnedSkill | None:
        if not key:
            return None
        exact = self._entries.get(key)
        if exact is not None and (kind is None or exact.kind == kind):
            return exact

        q_tokens = _content_tokens(key)
        best_score = 0.0
        best_entry: LearnedSkill | None = None
        for entry in self._entries.values():
            if kind is not None and entry.kind != kind:
                continue
            e_tokens = _content_tokens(entry.key)
            shared = len(q_tokens & e_tokens)
            union = len(q_tokens | e_tokens)
            if entry.kind == "fact":
                if not q_tokens or not e_tokens:
                    continue
                if q_tokens == e_tokens:
                    return entry
                if shared >= 2 and union > 0:
                    jaccard = shared / union
                    if jaccard >= 0.80 and jaccard > best_score:
                        best_score = jaccard
                        best_entry = entry
                continue
            if shared >= 2 and union > 0:
                jaccard = shared / union
                if jaccard >= 0.65 and jaccard > best_score:
                    best_score = jaccard
                    best_entry = entry
            ratio = difflib.SequenceMatcher(None, key, entry.key).ratio()
            if ratio >= 0.84 and ratio > best_score:
                best_score = ratio
                best_entry = entry
        return best_entry

    def lookup(self, query: str, *, kind: str | None = None) -> LearnedSkill | None:
        """Find a matching learned skill, refreshing its hit count and LRU timestamp."""
        key = normalize_skill_key(query)
        if not key:
            return None
        with self._lock:
            entry = self._match_locked(key, kind=kind)
            if entry is None:
                return None
            entry.hits += 1
            entry.updated_at = time.time()
            self._persist_locked()
            return LearnedSkill(**asdict(entry))

    def save(
        self,
        *,
        goal: str,
        safe_uri: str = "",
        hint: str = "",
        answer: str = "",
        source: str = "",
        kind: str = "action",
        recipe: list[str] | None = None,
    ) -> LearnedSkill | None:
        """Redact, validate, upsert, evict LRU if over cap, and persist atomically."""
        clean_goal = self._redact(goal)[:140]
        key = normalize_skill_key(clean_goal)
        if not key:
            return None
        raw_uri = (safe_uri or "").strip()
        valid_uri = raw_uri if (raw_uri and _SAFE_URI_RE.match(raw_uri)) else ""
        clean_hint = self._redact(hint)[:180]
        clean_answer = self._redact(answer)[:280]
        clean_source = self._redact(source)[:60]
        clean_recipe = [
            s for s in (self._redact(str(step))[:80] for step in (recipe or [])) if s
        ][:5]
        if not (valid_uri or clean_hint or clean_answer or clean_recipe):
            return None
        clean_kind = kind if kind in ("action", "fact") else "action"

        with self._lock:
            existing = self._entries.get(key)
            hits = (existing.hits + 1) if existing is not None else 1
            entry = LearnedSkill(
                key=key,
                goal=clean_goal,
                safe_uri=valid_uri,
                hint=clean_hint,
                answer=clean_answer,
                source=clean_source,
                kind=clean_kind,
                hits=hits,
                updated_at=time.time(),
                recipe=clean_recipe,
            )
            self._entries[key] = entry
            self._persist_locked()
            kept = self._entries.get(key)
            return LearnedSkill(**asdict(kept)) if kept is not None else None

    def forget(self, query: str) -> bool:
        """Delete one matching learned skill from disk."""
        key = normalize_skill_key(query)
        if not key:
            return False
        with self._lock:
            entry = self._match_locked(key, kind=None)
            if entry is None:
                return False
            self._entries.pop(entry.key, None)
            self._persist_locked()
            return True

    def clear(self) -> int:
        """Remove all learned skills from memory and disk."""
        with self._lock:
            removed = len(self._entries)
            self._entries.clear()
            try:
                self._path.unlink(missing_ok=True)
            except OSError:
                pass
            return removed

    def stats(self) -> dict[str, Any]:
        """Return count, on-disk byte size, configured cap, and path."""
        with self._lock:
            count = len(self._entries)
            try:
                size_bytes = self._path.stat().st_size if self._path.is_file() else 0
            except OSError:
                size_bytes = 0
            return {
                "count": count,
                "bytes": size_bytes,
                "max_bytes": self._max_bytes,
                "path": str(self._path),
            }
