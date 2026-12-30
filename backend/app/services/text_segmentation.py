"""Chinese jieba segmentation and safe SQLite FTS5 query helpers for lore chunks."""

from __future__ import annotations

import logging
import re

import jieba

# Suppress jieba's noisy dictionary-loading logs on stdout/stderr.
jieba.setLogLevel(logging.WARNING)

# Matches meaningful token characters: CJK Unified Ideographs + extensions, Kana/Hangul,
# Latin/Unicode alphanumerics, and underscores. Pure punctuation or whitespace tokens are dropped.
_MEANINGFUL_TOKEN_RE = re.compile(r"[\w\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_WHITESPACE_RE = re.compile(r"\s+")
_CJK_SPAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")

# Minimal Chinese/English function words skipped only when other content terms exist in a query,
# so long natural-language questions don't lose precision on AND queries.
_QUERY_STOPWORDS: frozenset[str] = frozenset(
    {
        "的",
        "了",
        "呢",
        "吗",
        "吧",
        "啊",
        "呀",
        "是",
        "在",
        "和",
        "与",
        "及",
        "或",
        "把",
        "被",
        "让",
        "给",
        "对",
        "于",
        "从",
        "向",
        "中",
        "里",
        "上",
        "下",
        "这",
        "那",
        "这个",
        "那个",
        "什么",
        "怎么",
        "为什么",
        "为何",
        "哪",
        "哪个",
        "哪里",
        "谁",
        "有",
        "没有",
        "可以",
        "请问",
        "关于",
        "the",
        "a",
        "an",
        "is",
        "are",
        "was",
        "were",
        "of",
        "in",
        "on",
        "to",
        "for",
        "and",
        "or",
        "what",
        "who",
        "why",
        "how",
    }
)

MAX_FTS_QUERY_TERMS = 24


def build_chunk_index_text(heading_path: str, content: str) -> str:
    """Compose canonical chunk text used consistently by both chunks_fts and chunks_vec."""
    cleaned_heading = heading_path.strip()
    cleaned_content = content.strip()
    if cleaned_heading and cleaned_content:
        return f"{cleaned_heading}\n{cleaned_content}"
    return cleaned_content or cleaned_heading


def _normalize_token(raw: str) -> str:
    token = _WHITESPACE_RE.sub("", raw).strip()
    if not token:
        return ""
    if not _MEANINGFUL_TOKEN_RE.search(token):
        return ""
    return token.lower()


def segment_text_for_fts(text: str) -> str:
    """Tokenize Chinese + mixed-language lore text with jieba.cut_for_search for FTS5 indexing."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    tokens: list[str] = []
    for raw in jieba.cut_for_search(cleaned):
        token = _normalize_token(raw)
        if token:
            tokens.append(token)
    return " ".join(tokens)


def extract_search_terms(query: str) -> list[str]:
    """Extract deduplicated searchable terms from a user query for FTS5 and UI highlighting."""
    cleaned = query.strip()
    if not cleaned:
        return []

    raw_terms: list[str] = []
    seen: set[str] = set()
    for raw in jieba.cut_for_search(cleaned):
        token = _normalize_token(raw)
        if not token or token in seen:
            continue
        seen.add(token)
        raw_terms.append(token)

    # Filter out generic stopwords only when substantive tokens remain.
    non_stop = [term for term in raw_terms if term not in _QUERY_STOPWORDS]
    terms = non_stop if non_stop else raw_terms
    return terms[:MAX_FTS_QUERY_TERMS]


def _quote_fts_term(term: str) -> str:
    escaped = term.replace('"', '""')
    return f'"{escaped}"'


def build_fts_match_queries(query: str) -> tuple[str | None, str | None, list[str]]:
    """Build safe (and_query, or_query, terms) for SQLite FTS5 MATCH.

    Every token is double-quoted so punctuation or FTS5 reserved keywords (AND/OR/NOT/NEAR)
    in user input can never trigger sqlite3.OperationalError syntax failures.
    """
    terms = extract_search_terms(query)
    if not terms:
        return None, None, []

    quoted = [_quote_fts_term(term) for term in terms]
    if len(quoted) == 1:
        single = quoted[0]
        return single, single, terms

    and_query = " AND ".join(quoted)
    or_query = " OR ".join(quoted)
    return and_query, or_query, terms


def find_matched_terms(query: str, terms: list[str], text: str) -> list[str]:
    """Return query terms (plus exact raw CJK spans) that actually appear in the matched text."""
    lowered_text = text.lower()
    matched: list[str] = []
    seen: set[str] = set()

    # Prefer highlighting longer exact phrases from the raw query first.
    cleaned_query = query.strip()
    if 2 <= len(cleaned_query) <= 32 and cleaned_query.lower() in lowered_text:
        matched.append(cleaned_query)
        seen.add(cleaned_query.lower())

    for span in _CJK_SPAN_RE.findall(cleaned_query):
        if len(span) >= 2 and span.lower() in lowered_text and span.lower() not in seen:
            matched.append(span)
            seen.add(span.lower())

    for term in sorted(terms, key=len, reverse=True):
        if term in lowered_text and term not in seen:
            matched.append(term)
            seen.add(term)

    return matched[:16]
