# Cnvrted Memory Proof

**Live demo:** https://minowau.github.io/cnvrted-memory-proof/

A working proof built for Cnvrted's founding-backend post — the exact four
things it lists, in one dependency-free Python repo — plus a novel
belief-revision layer on top:

| Cnvrted post | This repo |
|---|---|
| Hybrid keyword + vector search in Postgres, backed by benchmarks | `memory_proof.py` hybrid search (FTS5 BM25 + vector cosine, score fusion, per-result explanation) + `benchmark.py`; `schema.sql` is the same design on Postgres + pgvector + tsvector |
| LLM pipelines that turn messy data into clean, linked memory | Ingestion pipeline: clean → redact emails → extract entities/tags → dedupe by content hash → auto-link memories sharing an entity. Deterministic extractor here; an LLM extractor plugs into the same interface |
| MCP server and tools AI assistants use to read/write memory | `mcp_server.py` — stdio JSON-RPC MCP server: `memory_add`, `memory_search`, `memory_delete`, `memory_export`, `memory_share`, `workspace_stats`, `memory_beliefs`, `memory_contradictions`, `memory_explain` |
| Workspace privacy, safe sharing, deletion, export | Every query is workspace-scoped; share tokens are hashed, expiring and revocable; soft delete + hard purge; full JSON export |
| **Novel: belief revision** | Facts extracted on ingest; a newer memory contradicting an older one (same entity + attribute, different value) supersedes it — kept for provenance, hidden from search — and records the contradiction. `beliefs()` / `contradictions()` / `explain()` / `stale()` answer "what do we currently believe, and why?" |

## Run it (30 seconds, no dependencies)

```bash
python3 app.py            # demo + REST API at http://localhost:8000
python3 benchmark.py      # keyword vs vector vs hybrid, labelled synthetic set
python3 -m unittest discover -s tests -v
python3 mcp_server.py     # MCP stdio server
```

REST: `POST /api/add /api/search /api/delete /api/export /api/share /api/beliefs /api/contradictions /api/explain`
with `{"workspace": "demo", "query": "money back for double charge"}`.

MCP config example:

```json
{"mcpServers": {"memory": {"command": "python3", "args": ["mcp_server.py"]}}}
```

## Benchmark (synthetic, labelled — not production numbers)

70 memories, 10 paraphrased queries with gold topics, measured locally:

```
keyword  recall@5=0.60
vector   recall@5=1.00
hybrid   recall@5=1.00   p50 ≈ 7.5ms
```

Hybrid matches vector on paraphrases and keeps keyword precision on exact
terms (try both modes in the live demo). The fusion bonus weight was tuned
on this set; a real deployment tunes on real query logs.

## Honest limits

- Local embeddings are deterministic hashing vectors with synonym expansion,
  not a model. `embed()` is the single swap point for a real embedding model;
  `schema.sql` shows the pgvector version.
- Entity/fact extraction is deterministic, not an LLM call — same interface,
  cheaper to test, weaker recall. Belief revision only fires for named
  entities, to avoid false contradictions between unrelated memories.
- Single-node SQLite locally; the Postgres schema is the production shape.

## Tests

11 tests: paraphrase retrieval, workspace isolation, dedupe + email
redaction, auto-linking, share revoke/expire, delete + purge, export
hygiene, MCP tools end to end, belief-revision supersession,
false-conflict guards, MCP belief tools.

Built by Jaswant Prabhas Jupalli (IIIT Bangalore) — github.com/minowau
