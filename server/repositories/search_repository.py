import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlmodel import Session

from server.config import CONFIG
from server.utils.enums.search_entity_type import SearchEntityType

# pg_trgm word_similarity threshold for the `<%` operator (default 0.6 is too
# strict for typos like "calclo" -> "calculo").
TRGM_WORD_SIMILARITY_THRESHOLD = 0.45

# Shorter terms ("b2", "04") only match by full-text: trigrams of 2-3 letters
# match far too much.
MIN_FUZZY_TERM_LENGTH = 4

# Score added to documents of a type named in the query ("prova", "sala"):
# as much as an exact match, so "prova de calculo" puts an exam titled only
# "P1" (no title similarity at all) above the Cálculo subject itself.
INTENT_BOOST = 1.0

# Words that name a type of result instead of describing one: "professor
# levy" looks for a professor called Levy, and no document holds the word
# "professor". They become a score boost for that type (not a filter, so
# "prova de calculo" still shows the subject when no exam matches). Keys are
# normalize_query() output. "monitoria" is left out on purpose: it is in the
# titles, so it is useful text. So are "p1"/"p2": exam titles hold them.
INTENT_WORDS: dict[str, SearchEntityType] = {
    **dict.fromkeys(
        ["professor", "professora", "professores", "prof", "profa", "docente"],
        SearchEntityType.PROFESSOR,
    ),
    **dict.fromkeys(["prova", "provas", "exame", "exames"], SearchEntityType.EXAM),
    **dict.fromkeys(["sala", "salas"], SearchEntityType.CLASSROOM),
    **dict.fromkeys(["predio", "predios", "edificio"], SearchEntityType.BUILDING),
    **dict.fromkeys(
        ["disciplina", "disciplinas", "materia", "materias"],
        SearchEntityType.SUBJECT,
    ),
    **dict.fromkeys(["turma", "turmas"], SearchEntityType.CLASS),
    **dict.fromkeys(
        ["evento", "eventos", "palestra", "palestras", "workshop"],
        SearchEntityType.EVENT,
    ),
    **dict.fromkeys(["reuniao", "reunioes"], SearchEntityType.MEETING),
}

# Arbitrary, stable key so only one worker refreshes the view at a time.
REFRESH_ADVISORY_LOCK_KEY = 7_340_211

# Shared CASE for "how current is this document": classes/subjects/professors
# of the running period first, then upcoming ones, then the rest. Documents
# without dates (buildings, classrooms) stay neutral.
_TIME_BOOST = """
    CASE
        WHEN d.starts_at IS NULL THEN 0.15
        WHEN current_date BETWEEN d.starts_at AND d.ends_at THEN 0.3
        WHEN d.starts_at > current_date THEN 0.2
        ELSE 0.0
    END
"""

_TIME_ORDER = """
    CASE
        WHEN d.starts_at IS NULL THEN 1
        WHEN current_date BETWEEN d.starts_at AND d.ends_at THEN 0
        WHEN d.starts_at > current_date THEN 1
        ELSE 2
    END
"""

# Each query term is matched on its own: by full-text (stem, no accents) or,
# for terms of at least MIN_FUZZY_TERM_LENGTH letters, by trigram word
# similarity (typos). Stopwords ("de", "para") are left out of the count.
# Only the best coverage level present is kept: when some document matches
# every term, nothing partial shows up; otherwise the documents matching the
# most terms do, down to half of them. So a lone extra word no longer empties
# the result, and partial matches never mix with complete ones.
_SEARCH_SQL = text(
    f"""
    WITH params AS (
        SELECT
            CAST(:q AS text) AS q_norm,
            to_tsquery('pt_unaccent', CAST(:tsq_any AS text)) AS tsq_any
    ),
    useful AS (
        SELECT t.term, t.ord, to_tsquery('pt_unaccent', t.tsq) AS tq
        FROM unnest(CAST(:terms AS text[]), CAST(:term_tsqs AS text[]))
             WITH ORDINALITY AS t(term, tsq, ord)
        WHERE numnode(to_tsquery('pt_unaccent', t.tsq)) > 0
    ),
    -- n: terms that count. q_terms: them joined, for the similarity scores
    -- (a stopword like "de" would only dilute them).
    term_count AS (
        SELECT count(*) AS n,
               COALESCE(string_agg(term, ' ' ORDER BY ord), '') AS q_terms
        FROM useful
    ),
    -- One lookup per term, each on its own index (GIN tsv / GIN trigram):
    -- written as a single OR, Postgres falls back to a sequential scan.
    -- The UNION keeps one row per (term, document), so count(*) is the
    -- number of terms the document matches.
    term_hits AS (
        SELECT h.doc_key, count(*) AS matched
        FROM useful u
        CROSS JOIN LATERAL (
            SELECT d.doc_key
            FROM search_document d
            WHERE d.tsv @@ u.tq
              AND d.entity_type = ANY(CAST(:types AS text[]))
            UNION
            SELECT d.doc_key
            FROM search_document d
            WHERE length(u.term) >= :min_fuzzy
              AND d.search_text %> u.term
              AND d.entity_type = ANY(CAST(:types AS text[]))
        ) h
        GROUP BY h.doc_key
    ),
    -- An exact key, or the trigram of a single-word query (:phrase, NULL
    -- otherwise), counts as every term: codes like "b2-04" are parsed as
    -- "b2" + "-04", so "04" alone never matches the tsvector. (The trigram
    -- of a multi-word query would let "levy calculo" pass as complete on
    -- "calculo" alone.)
    phrase_hits AS (
        SELECT d.doc_key, c.n AS matched
        FROM search_document d
        CROSS JOIN term_count c
        WHERE d.search_text %> CAST(:phrase AS text)
          AND d.entity_type = ANY(CAST(:types AS text[]))
        UNION ALL
        SELECT d.doc_key, c.n AS matched
        FROM search_document d
        CROSS JOIN params p
        CROSS JOIN term_count c
        WHERE p.q_norm = ANY(d.exact_keys)
          AND d.entity_type = ANY(CAST(:types AS text[]))
    ),
    matches AS (
        SELECT doc_key, max(matched) AS matched
        FROM (
            SELECT * FROM term_hits UNION ALL SELECT * FROM phrase_hits
        ) x
        GROUP BY doc_key
    ),
    kept AS (
        SELECT l.doc_key, l.matched
        FROM (
            SELECT m.*, max(m.matched) OVER () AS best FROM matches m
        ) l
        CROSS JOIN term_count c
        WHERE l.matched = l.best
          AND l.matched >= GREATEST(1, ceil(c.n / 2.0))
    ),
    scored AS (
        SELECT
            d.doc_key, d.entity_type, d.entity_id, d.title, d.subtitle,
            d.payload, d.edges, k.matched < c.n AS partial,
            ts_rank_cd(d.tsv, p.tsq_any, 32)
            + 0.5 * word_similarity(c.q_terms, f_unaccent(lower(d.title)))
            + 0.2 * word_similarity(c.q_terms, d.search_text)
            + CASE WHEN p.q_norm = ANY(d.exact_keys) THEN 1.0 ELSE 0.0 END
            + CASE WHEN d.entity_type = ANY(CAST(:boost_types AS text[]))
                   THEN :intent_boost ELSE 0.0 END
            + {_TIME_BOOST}
            + 0.2 * d.prior
            -- Learned from the clicks (searchdocumentpopularity, 0..1); only
            -- reorders what already matched. Off with weight 0.
            + :popularity_weight * COALESCE(pop.popularity, 0.0) AS score
        FROM kept k
        JOIN search_document d ON d.doc_key = k.doc_key
        LEFT JOIN searchdocumentpopularity pop ON pop.doc_key = d.doc_key
        CROSS JOIN params p
        CROSS JOIN term_count c
    ),
    ranked AS (
        SELECT
            s.*,
            row_number() OVER (
                PARTITION BY s.entity_type ORDER BY s.score DESC, s.title
            ) AS rn,
            count(*) OVER (PARTITION BY s.entity_type) AS total
        FROM scored s
    )
    SELECT doc_key, entity_type, entity_id, title, subtitle, payload, edges,
           score, total, partial
    FROM ranked
    WHERE rn <= :limit
    ORDER BY score DESC, title
    """
)

_RELATED_SQL = text(
    f"""
    SELECT doc_key, entity_type, entity_id, title, subtitle, payload, edges,
           0.0 AS score, total
    FROM (
        SELECT
            d.*,
            row_number() OVER (
                PARTITION BY d.entity_type
                ORDER BY {_TIME_ORDER}, d.ends_at DESC NULLS LAST,
                         d.prior DESC, d.title
            ) AS rn,
            count(*) OVER (PARTITION BY d.entity_type) AS total
        FROM search_document d
        WHERE (d.edges @> ARRAY[CAST(:doc_key AS text)]
               OR d.doc_key = ANY(CAST(:edges AS text[])))
          AND d.doc_key <> :doc_key
    ) x
    WHERE rn <= :limit
    ORDER BY entity_type, rn
    """
)


@dataclass
class SearchHit:
    doc_key: str
    entity_type: SearchEntityType
    entity_id: str
    title: str
    subtitle: str | None
    score: float
    total: int
    payload: dict[str, Any] = field(default_factory=dict)
    edges: list[str] = field(default_factory=list)
    # True when the hit matches only some of the query terms (no document
    # matched all of them).
    partial: bool = False


@dataclass(frozen=True)
class ParsedQuery:
    """`terms`: the words matched against the documents. `intent_types`: the
    types named in the query ("professor", "prova"), boosted in the score.
    `core`: the normalized query without those words, for similarity and
    exact matches ("sala b2-04" -> "b2-04")."""

    terms: list[str]
    intent_types: list[SearchEntityType]
    core: str


def normalize_query(query: str) -> str:
    """Lower-case, strip accents and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", query.lower())
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.split())


def _tokens(text_: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text_)


def parse_query(query: str) -> ParsedQuery:
    """Split the query into the terms to match and the types it names (see
    INTENT_WORDS). When the query is only type words ("provas", "sala"),
    they stay as plain terms and no intent is taken, as before."""
    normalized = normalize_query(query)
    tokens = _tokens(normalized)
    terms = [t for t in tokens if t not in INTENT_WORDS]
    if not terms:
        return ParsedQuery(terms=tokens, intent_types=[], core=normalized)
    intent_types = list(
        dict.fromkeys(INTENT_WORDS[t] for t in tokens if t in INTENT_WORDS)
    )
    core_words = [
        w for w in normalized.split() if (_tokens(w) or [w])[0] not in INTENT_WORDS
    ]
    return ParsedQuery(
        terms=terms, intent_types=intent_types, core=" ".join(core_words)
    )


def build_term_tsqueries(terms: list[str]) -> list[str]:
    """One safe to_tsquery() input per term, with a prefix match on the last
    one so results show up while the user types. Terms are [a-z0-9] tokens,
    so the output never carries tsquery operators from the user."""
    if not terms:
        return []
    return [*terms[:-1], f"{terms[-1]}:*"]


class SearchRepository:
    @staticmethod
    def _to_hits(rows: Any) -> list[SearchHit]:
        return [
            SearchHit(
                doc_key=row.doc_key,
                entity_type=SearchEntityType(row.entity_type),
                entity_id=row.entity_id,
                title=row.title,
                subtitle=row.subtitle,
                score=float(row.score),
                total=int(row.total),
                payload=row.payload or {},
                edges=list(row.edges or []),
                partial=bool(getattr(row, "partial", False)),
            )
            for row in rows
        ]

    @staticmethod
    def search(
        *,
        query: str,
        types: list[SearchEntityType],
        limit_per_type: int,
        session: Session,
    ) -> list[SearchHit]:
        """Best `limit_per_type` documents of each type for `query`, ordered by
        score. Each hit carries the total number of matches of its type, and
        whether it matches only part of the query (see _SEARCH_SQL)."""
        parsed = parse_query(query)
        term_tsqs = build_term_tsqueries(parsed.terms)
        if not term_tsqs or not types:
            return []
        connection = session.connection()
        connection.execute(
            text("SELECT set_config('pg_trgm.word_similarity_threshold', :t, true)"),
            {"t": str(TRGM_WORD_SIMILARITY_THRESHOLD)},
        )
        rows = connection.execute(
            _SEARCH_SQL,
            {
                "q": parsed.core,
                "phrase": (
                    parsed.core
                    if " " not in parsed.core
                    and len(parsed.core) >= MIN_FUZZY_TERM_LENGTH
                    else None
                ),
                "tsq_any": " | ".join(term_tsqs),
                "terms": parsed.terms,
                "term_tsqs": term_tsqs,
                "min_fuzzy": MIN_FUZZY_TERM_LENGTH,
                "boost_types": [t.value for t in parsed.intent_types],
                "intent_boost": INTENT_BOOST,
                "popularity_weight": CONFIG.search_popularity_weight,
                "types": [t.value for t in types],
                "limit": limit_per_type,
            },
        )
        return SearchRepository._to_hits(rows)

    @staticmethod
    def related(
        *, hit: SearchHit, limit_per_type: int, session: Session
    ) -> list[SearchHit]:
        """Documents one edge away from `hit`, in both directions: those that
        point to it (a subject's classes) and those it points to (a class's
        subject, professors, classroom and building)."""
        rows = session.connection().execute(
            _RELATED_SQL,
            {"doc_key": hit.doc_key, "edges": hit.edges, "limit": limit_per_type},
        )
        return SearchRepository._to_hits(rows)

    @staticmethod
    def get_by_doc_key(*, doc_key: str, session: Session) -> SearchHit | None:
        rows = session.connection().execute(
            text(
                "SELECT doc_key, entity_type, entity_id, title, subtitle, payload, "
                "edges, 0.0 AS score, 1 AS total "
                "FROM search_document WHERE doc_key = :doc_key"
            ),
            {"doc_key": doc_key},
        )
        hits = SearchRepository._to_hits(rows)
        return hits[0] if hits else None

    @staticmethod
    def refresh(*, session: Session) -> bool:
        """Rebuild the search index without blocking readers. Returns False
        (and does nothing) when another worker is already refreshing it."""
        connection = session.connection()
        locked = connection.execute(
            text("SELECT pg_try_advisory_xact_lock(:key)"),
            {"key": REFRESH_ADVISORY_LOCK_KEY},
        ).scalar()
        if not locked:
            return False
        connection.execute(
            text("REFRESH MATERIALIZED VIEW CONCURRENTLY search_document")
        )
        session.commit()
        return True
