# Public general search

`GET /search?q=...` powers the "search anything" page of the frontend. It finds
subjects, classes, classrooms, buildings, professors and approved reservations
(exams, events, and meetings that are monitorias) from one free-text query,
without any AI model: only Postgres full-text search and `pg_trgm`.

The theory behind each part (stemming, inverted index, cover density ranking,
trigrams, the entity graph, PageRank) is explained, in Portuguese, in the
frontend developer docs: `USPolis-Admin-Frontend/docs/dev/search/index.md`
(published under Referência → Busca geral).

`GET /search/documents/{doc_key}` returns one document with its related ones;
the frontend uses it when a result is clicked.

## How it works

1. **Index.** The materialized view `search_document`
   (`migrations/versions/5c8e1f2a9b47_create_search_document_view.py`) holds one
   row per public entity. Professors are not a table: they come from the
   `professors[]` arrays of `class` and `subject`, keyed by a slug of the
   normalized name, with the crawler's `(R)` marker removed
   (`clean_professor_name`), so `(R) João Silva` and `João Silva` are one document.
2. **Identity.** `entity_id` is only unique within a type (each table has its
   own id sequence), so the key is `doc_key = "<entity_type>:<entity_id>"`.
3. **Type words** (`parse_query`, `INTENT_WORDS`). Words that name a type of
   result ("professor", "prova", "sala", "prédio", "disciplina", "turma",
   "evento", "reunião" and plurals) are not searched as text: no professor
   document holds the word "professor". They become `intent_types`, a score
   boost for that type, never a filter, so "prova de cálculo" still shows the
   subject when no exam matches. A query made only of type words ("provas")
   searches them as text, as before. "monitoria", "p1" and "p2" are not type
   words: titles hold them.
4. **Matching, term by term.** Only `[a-z0-9]` tokens survive, and the last
   one gets a prefix match so results show up while the user types. Each term
   is matched on its own: by the weighted `tsvector` (config `pt_unaccent`:
   Portuguese stemming + accent folding) or, for terms of 4+ letters, by
   `pg_trgm` word similarity of at least 0.45 (typos). Stopwords ("de",
   "para") are not counted. An exact key, or the trigram of a single-word
   query, counts as every term (`b2-04` is parsed as `b2` + `-04`).
5. **Best coverage level.** Only the documents matching the most terms are
   kept, down to half of the terms:

   | Query | Result |
   |---|---|
   | `calculo diferencial` | documents with both words, as before |
   | `levy calculo` (no document has both) | documents with one of them, `partial: true` |
   | `levy fotossintese genetica` | nothing: one word out of three is under half |

   So a lone extra word no longer empties the result, and partial results
   never mix with complete ones. Each lookup uses its own GIN index (a single
   `OR` falls back to a sequential scan): under 10 ms for most queries on the
   ~5,200 documents of the dev dump, 60 to 80 ms for the broadest ones
   ("provas", "b2-04"), which spend it scoring hundreds of matches.
6. **Ranking** (`SearchRepository.search`), over the terms that count (no
   stopwords, no type words):

   | Term | Weight | Why |
   |---|---|---|
   | `ts_rank_cd` against the OR of the terms (normalized to 0..1) | 1.0 | lexical match, code/name (A) > professors/building (B) > rooms (C) |
   | word similarity with the title | 0.5 | the document whose *title* matches wins (a professor over the subjects that list them) |
   | word similarity with all the text | 0.2 | typos and partial matches anywhere |
   | exact code/name (`exact_keys`) | +1.0 | `MAC0110`, `B2-04`, `Biênio` go to the top |
   | type named in the query (`intent_types`) | +1.0 | "prova de cálculo" puts an exam titled only "P1" above the subject |
   | time | 0 to 0.3 | current period > upcoming > undated (rooms, buildings) > past |
   | `prior` | 0.2 | log-normalized degree per type (classes of a subject, schedules of a room) |

   The response carries `partial` (and `partial` per item) and
   `intent_types`, so the page can say why it shows what it shows.

7. **Graph expansion.** The `edges` column is the adjacency list of the entity
   graph (class → subject, professors, classroom, building; subject → professors;
   classroom → building; professor → subjects). The top result is expanded one
   edge away in both directions (`SearchRepository.related`), with a GIN index
   on `edges`. That is the "knowledge panel" of the response (`top.related`).

## Freshness

The view is rebuilt with `REFRESH MATERIALIZED VIEW CONCURRENTLY` (readers are
never blocked) every `SEARCH_INDEX_REFRESH_SECONDS` (default 600) by
`server/services/cron/search_index_task.py`. Every worker runs the timer; a
Postgres advisory lock makes the others skip while one is refreshing. Changes
take up to that interval to show up in the search.

Manual refresh: `REFRESH MATERIALIZED VIEW CONCURRENTLY search_document;`

## Reservations and privacy

- One document per reservation, `doc_key = "reservation:<id>"`, typed by its
  child row (`exam`, `event`, `meeting`). Only `APPROVED` reservations.
- Meetings are private by default. Only meetings whose title contains
  "monitoria" are indexed, because a third of the approved monitorias are
  booked as meetings today. Monitorias have no type of their own yet.
- The reservation `reason` is never indexed, and only events expose their
  `link` (a meeting link may be private).
- A reservation links to its classroom/building, to the exam's subject and
  classes (`examclasslink`), and to any subject whose code appears in the title
  (`PEA3306`, `PEA 3306`, `4323101`).
- The payload carries the real occurrence dates, so the frontend can tell
  "happening now", "today at 15:00" or "next: 24/11".

## Query log

`POST /search/log` (body `{"q": "...", "types": [...]}`, always `204`) records
a search the user settled on, so we can see what people look for and do not
find. The frontend calls it once per query, when the query stays unchanged for
2 s or when a result is opened, never on every keystroke (that would log every
prefix).

Table `searchquerylog` (model
`server/models/database/search_query_log_db_model.py`), **aggregated per day**:
one row per `(day, query, types)` (unique key), with counters.

| Column | Content |
|---|---|
| `day` | Brazil date |
| `query` | normalized query (`normalize_query`: lower case, no accents, single spaces) |
| `types` | sorted type filter; empty means all types |
| `searches` / `empty_searches` | searches that day / of those, how many returned nothing |
| `last_result_count` | matches of the latest search, **recomputed by the server**, never taken from the client |
| `last_searched_at` | time of the latest search |

Partial results (see "Best coverage level") count as results: a query that
only matched some of its words is not an empty search. Not recorded yet:
whether the result was only partial, which would show what people do not find
in full.

### Privacy

No user, IP, user agent or session id is stored, and the per-day aggregation
drops the time of each search, so searches cannot be linked to a person or to
each other. Queries that look like personal data (an `@`, or 8+ digits
possibly split by `.`, `-`, `/` or spaces: CPF, phone, 8-digit USP numbers)
are accepted but not stored (`is_loggable_query`); 7-digit subject codes are
still logged. Rows older than `SEARCH_LOG_RETENTION_DAYS` (default 365) are
deleted by the daily task `purge_old_search_logs`.

### Flood guards

The endpoint is public and has no session (the cookie CSRF check does not
apply, and CORS only stops browsers on other sites), so anyone can write to
it. `server/services/search_log_service.py` keeps that from flooding the
database:

1. **Aggregation.** Repeating a query only bumps the counters of its row
   (`INSERT ... ON CONFLICT DO UPDATE`), so requests alone never grow the
   table; only distinct queries do, and only they spend the quotas below.
2. **Per-IP quota.** One client may add at most
   `SEARCH_LOG_MAX_NEW_QUERIES_PER_IP_PER_DAY` (default 200) new rows per day,
   counted in Redis like the rate limiter (key `sl:ip:<ip>:<day>`, 2-day TTL,
   IPv6 grouped by /64, IP from `request.client`, which Uvicorn resolves from
   `X-Forwarded-For` only for trusted proxies). The IP never reaches Postgres.
   200 leaves room for the USP NAT IPs (dozens of people behind one IP),
   since repeated queries cost nothing.
3. **Daily cap.** At most `SEARCH_LOG_MAX_NEW_QUERIES_PER_DAY` (default 5000)
   new rows per day for everyone, checked in Postgres, so it holds even
   without Redis. With the retention this bounds the table at
   5000 x 365 = 1.8M rows, about 365 MB worst case (~200 bytes per row with
   its index), however many IPs attack. One IP alone fills at most 4% of a
   day's cap.

A dropped search is still a `204` (the search already happened; only its
record is lost), and known queries of the day keep being counted. Each cap
logs a warning once per day and worker when reached. Without Redis (unset or
unreachable, or any Redis error) the per-IP quota fails open, like the rate
limiter; the daily cap still applies. The result count search only runs when
something will be written, so dropped records cost no extra search. On top of
all this, every request goes through the API-wide per-IP rate limit.

Not prevented: inflating the count of an existing query to push it up the
report. It does not grow the database, only skews the report, and is bounded
by the rate limit. The two caps are approximate under concurrency (two new
queries checked at the same time may both pass the last slot).

### Admin summary

`GET /admin/search-logs/summary?days=30&only_empty=false&limit=50` (admin)
returns the window totals (`total_searches`, `distinct_queries`,
`empty_searches`) and one row per normalized query, all type filters and days
together (`searches`, `empty_searches`, `last_result_count`,
`last_searched_at`). `days=30` means today and the 29 days before. With
`only_empty=true` it lists the queries that returned nothing at least once,
most frequent first: the gaps of the search. With `only_unclicked=true`, the
queries that found something but whose results nobody opened. Each row also
carries `clicks`, and the totals `clicked_queries`. The frontend page is
Admin › Registro de Buscas (`/admin/search-logs`), tab "Consultas".

`GET /admin/search-logs/documents?days=30&sort=clicks|trending&limit=50`
(admin) lists the documents opened from the search (see below): clicks,
impressions, CTR and trend per document (type and title come from the index;
none when the document left it), the measured CTR per position and the mean
position of the opened results. Tab "Documentos" of the same page.

## Learning from the history

The query log shows what people do not find; to improve the ranking we also
need what they choose. As links are votes for pages in PageRank, opening a
result is a vote for a document.

**The signal is the click, not the impression.** "How often a document was
shown" measures our own ranking: using it as popularity feeds the
rich-get-richer loop. Impressions are only the denominator.

**Collection** (`server/services/search_log_service.py`,
`server/repositories/search_stats_repository.py`):

- *Impressions*: when `POST /search/log` records a search, the search the
  server already redoes (shaped like the page: 5 per type, 20 under a single
  type filter) gives the top 10 by score, counted at positions 1 to 10. Once
  per IP, query and day (Redis `si:<ip>:<day>:<sha1>`), or repeating the
  request would lower the click-through of what was shown.
- *Clicks*: `POST /search/click {q, types?, doc_key, source}` with
  `source` = `result` (a list item) or `related` (the highlight panel).
  - The server redoes the search and only credits a document it returns, or,
    for `related`, one edge away from a result. So nobody can inflate an
    arbitrary document.
  - The position is computed here.
  - Once per IP, document and day (`sc:doc:...`), and up to
    `SEARCH_CLICK_MAX_PER_IP_PER_DAY` documents per IP and day.
  - Without Redis, it fails open.

| Table | Content |
|---|---|
| `searchdocumentdaily` | per (day, doc_key): impressions, clicks, expected clicks |
| `searchclickdaily` | per (day, query, types, doc_key): clicks (no row for queries that look like personal data) |
| `searchpositiondaily` | per (day, position 1-10): impressions, clicks (the measured CTR curve) |
| `searchdocumentpopularity` | derived: popularity and trend per document |

The history is kept forever by default (`SEARCH_STATS_RETENTION_DAYS=0`).
Aging is computed when reading, as exponential decay: a click `age` days old
weighs `0.5^(age / half_life)`. It is the "aging" page-replacement idea, but
exact because nothing is thrown away: the half-life can be retuned and
replayed on the history, and seasonality (same time last semester) stays
possible.

**Recompute** (`SearchStatsRepository.recompute_popularity`, after every
index refresh, only in the worker holding the refresh lock):

```
clicks_d   = sum(clicks * 0.5^(age / 30))            SEARCH_POPULARITY_HALF_LIFE_DAYS
expected_d = sum(expected_clicks * 0.5^(age / 30))   expected = sum of 0.3 / position
coec       = (clicks_d + 5) / (expected_d + 5)       1 is neutral
popularity = ln(1 + clicks_d) / max of its type * clamp(coec, 0.5, 1.5) / 1.5
trend      = daily rate with a 7-day half-life / daily rate with a 30-day one
```

Rates divide by the total weight of the days since the collection started,
so a young history does not look quiet.

**Against rich-get-richer:**

1. Popularity only reorders: it is a score term
   (`+ SEARCH_POPULARITY_WEIGHT * popularity`), never a match condition.
2. COEC (clicks over expected clicks) corrects the position bias: a document
   shown at the top a lot but rarely opened goes down.
3. Decay: last semester's favorites cool down on their own.
4. Per-type 0..1 scale and a capped weight (0.3 at most, under the title and
   exact-match terms).

**Off by default**: `SEARCH_POPULARITY_WEIGHT=0`. Collect a few weeks of
clicks, watch the mean click position and the CTR per position, then turn it
on (0.1 to 0.3) and compare. Next steps: per-query boost from
`searchclickdaily`, personalized PageRank seeded by the clicks instead of the
degree prior, seasonality.

## Not indexed yet

Institutional events. To add a type: add a `*_docs` CTE to the view with the
same columns, add it to `SearchEntityType`, and write a migration that
recreates the view. See also `docs/BACKLOG.md`.
