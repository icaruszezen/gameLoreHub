"""Chinese jieba segmentation, per-game entity lexicon, and safe SQLite FTS5 query helpers."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from functools import lru_cache

import jieba

# Suppress jieba's noisy dictionary-loading logs on stdout/stderr.
jieba.setLogLevel(logging.WARNING)

# Matches meaningful token characters: CJK Unified Ideographs + extensions, Kana/Hangul,
# Latin/Unicode alphanumerics, and underscores. Pure punctuation or whitespace tokens are dropped.
_MEANINGFUL_TOKEN_RE = re.compile(r"[\w\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_WHITESPACE_RE = re.compile(r"\s+")
_CJK_SPAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_PAREN_ANNOTATION_RE = re.compile(r"[（(][^（）()]{1,16}[）)]")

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
MAX_LEXICON_TERMS = 2000


def build_chunk_index_text(
    heading_path: str,
    content: str,
    *,
    document_title: str = "",
) -> str:
    """Compose canonical chunk text used consistently by FTS5, embeddings, and Rerank."""
    cleaned_title = document_title.strip()
    cleaned_heading = heading_path.strip()
    cleaned_content = content.strip()

    header = cleaned_heading
    if cleaned_title:
        if not header:
            header = cleaned_title
        elif cleaned_title.casefold() not in header.casefold():
            header = f"{cleaned_title} / {header}"

    if header and cleaned_content:
        return f"{header}\n{cleaned_content}"
    return cleaned_content or header


def _normalize_token(raw: str) -> str:
    token = _WHITESPACE_RE.sub("", raw).strip()
    if not token:
        return ""
    if not _MEANINGFUL_TOKEN_RE.search(token):
        return ""
    return token.lower()


def _extract_lexicon_candidates(raw_term: str) -> list[str]:
    """Extract clean normalized CJK-bearing domain phrases (2..16 chars) from an entity term."""
    candidates: list[str] = []
    base = raw_term.strip().strip("《》「」『』\"'“”")
    variants = [base]
    stripped_paren = _PAREN_ANNOTATION_RE.sub("", base).strip()
    if stripped_paren and stripped_paren != base:
        variants.append(stripped_paren)

    for variant in variants:
        cleaned = _WHITESPACE_RE.sub("", variant).strip().lower()
        if 2 <= len(cleaned) <= 16 and _CJK_SPAN_RE.search(cleaned):
            # Exclude punctuation-heavy strings so FTS5 tokenization stays crisp.
            if all(
                ch.isalnum() or "\u3400" <= ch <= "\u9fff" or ch in ("_", "-")
                for ch in cleaned
            ):
                candidates.append(cleaned)
    return candidates


def load_game_lexicon_terms_sync(conn: sqlite3.Connection) -> tuple[str, ...]:
    """Load strictly per-game CJK proper nouns from entities.name & aliases_json."""
    try:
        rows = conn.execute("SELECT name, aliases_json FROM entities").fetchall()
    except sqlite3.Error:
        return ()

    terms_set: set[str] = set()
    for row in rows:
        raw_name = str(row["name"] or "")
        for cand in _extract_lexicon_candidates(raw_name):
            terms_set.add(cand)
        raw_aliases = row["aliases_json"]
        if raw_aliases:
            try:
                parsed = json.loads(raw_aliases)
            except json.JSONDecodeError:
                parsed = []
            if isinstance(parsed, list):
                for alias in parsed:
                    if isinstance(alias, str):
                        for cand in _extract_lexicon_candidates(alias):
                            terms_set.add(cand)

    if not terms_set:
        return ()
    ordered = sorted(terms_set, key=lambda t: (-len(t), t))
    return tuple(ordered[:MAX_LEXICON_TERMS])


@lru_cache(maxsize=64)
def _compile_lexicon_regex(terms: tuple[str, ...]) -> re.Pattern[str] | None:
    if not terms:
        return None
    # Terms are pre-sorted longest-first so compound entity names match before substrings.
    pattern = "|".join(re.escape(term) for term in terms)
    return re.compile(pattern)


def segment_text_for_fts(
    text: str,
    *,
    extra_terms: tuple[str, ...] = (),
) -> str:
    """Tokenize Chinese + mixed-language lore text with jieba + per-game entity lexicon."""
    cleaned = text.strip()
    if not cleaned:
        return ""

    tokens: list[str] = []
    for raw in jieba.cut_for_search(cleaned):
        token = _normalize_token(raw)
        if token:
            tokens.append(token)

    if extra_terms:
        lowered = cleaned.lower()
        token_counts: dict[str, int] = {}
        for tok in tokens:
            token_counts[tok] = token_counts.get(tok, 0) + 1
        # Emit every matching whole per-game proper noun (including overlapping sub-terms
        # like both "终末地工业" and "终末地") matching its real occurrence count (capped
        # at 16) so BM25 term frequency favors core lore chunks over brief blurbs.
        for term in extra_terms:
            if not term or term not in lowered:
                continue
            target_tf = min(lowered.count(term), 16)
            existing_tf = token_counts.get(term, 0)
            if target_tf > existing_tf:
                tokens.extend([term] * (target_tf - existing_tf))
                token_counts[term] = target_tf

    return " ".join(tokens)


def extract_search_terms(
    query: str,
    *,
    extra_terms: tuple[str, ...] = (),
) -> list[str]:
    """Extract deduplicated searchable terms, keeping per-game entity phrases intact."""
    cleaned = query.strip()
    if not cleaned:
        return []

    raw_terms: list[str] = []
    protected_terms: set[str] = set()
    seen: set[str] = set()

    def _add_term(tok: str, *, protected: bool = False) -> None:
        if not tok or tok in seen:
            return
        seen.add(tok)
        raw_terms.append(tok)
        if protected:
            protected_terms.add(tok)

    lex_re = _compile_lexicon_regex(extra_terms)
    if lex_re is not None:
        lowered = cleaned.lower()
        pos = 0
        for match in lex_re.finditer(lowered):
            gap = cleaned[pos : match.start()]
            if gap.strip():
                for raw in jieba.cut_for_search(gap):
                    _add_term(_normalize_token(raw))
            _add_term(match.group(0), protected=True)
            pos = match.end()
        tail = cleaned[pos:]
        if tail.strip():
            for raw in jieba.cut_for_search(tail):
                _add_term(_normalize_token(raw))
    else:
        for raw in jieba.cut_for_search(cleaned):
            _add_term(_normalize_token(raw))

    # Filter out generic stopwords only when substantive tokens remain (never drop entity terms).
    non_stop = [
        term
        for term in raw_terms
        if term in protected_terms or term not in _QUERY_STOPWORDS
    ]
    terms = non_stop if non_stop else raw_terms
    return terms[:MAX_FTS_QUERY_TERMS]


def _quote_fts_term(term: str) -> str:
    escaped = term.replace('"', '""')
    return f'"{escaped}"'


def build_fts_match_queries(
    query: str,
    *,
    extra_terms: tuple[str, ...] = (),
) -> tuple[str | None, str | None, list[str]]:
    """Build safe (and_query, or_query, terms) for SQLite FTS5 MATCH.

    Every token is double-quoted so punctuation or FTS5 reserved keywords (AND/OR/NOT/NEAR)
    in user input can never trigger sqlite3.OperationalError syntax failures.
    """
    terms = extract_search_terms(query, extra_terms=extra_terms)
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
