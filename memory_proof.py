"""Cnvrted-style memory proof: hybrid search + linked memory + privacy.

Dependency-free (Python stdlib only) so it runs anywhere in seconds.

What this proves, mapped to the Cnvrted founding-backend post:
  1. Hybrid keyword + vector search, fused by score fusion,
     with per-result score explanations and a benchmark harness.
     (Local store is SQLite FTS5 + hashing embeddings; `schema.sql`
     shows the same design on Postgres + pgvector + tsvector.)
  2. LLM-style ingestion pipeline: messy text -> cleaned, tagged,
     entity-extracted, deduplicated, auto-linked memory.
     (Deterministic extractor here; the interface is where an LLM
     extractor plugs in.)
  3. Workspace privacy, safe sharing (hashed, expiring, revocable
     tokens), deletion (soft + purge) and export.
  4. NOVEL LAYER — belief revision: memory that knows when it is
     stale or contradicts itself. Facts are extracted on ingest;
     when a newer memory states a different value for the same
     entity+attribute, the older memory is superseded (kept for
     provenance, hidden from search), a contradiction is recorded,
     and `beliefs()` / `explain()` answer "what do we currently
     believe, and why?" Most memory products only accumulate;
     this one revises.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import sqlite3
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field

DIM = 256
TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-]*")
STOP = set("the a an and or of to in for on with is are was were be been it this that as at by from".split())

# Small synonym map so the local hashing embedding behaves a little
# like a semantic embedding on paraphrases. A real deployment swaps
# `embed()` for a model embedding; nothing else changes.
SYNONYMS = {
    "refund": ["payment", "money", "back", "charge"],
    "payment": ["billing", "charge", "invoice", "paid"],
    "login": ["auth", "sign", "signin", "password", "session"],
    "auth": ["login", "sign", "session", "token"],
    "slow": ["latency", "performance", "timeout", "fast"],
    "latency": ["slow", "performance", "response", "time"],
    "bug": ["error", "failure", "broken", "issue"],
    "error": ["bug", "failure", "exception"],
    "deploy": ["release", "ship", "production", "rollout"],
    "search": ["find", "query", "retrieval", "lookup"],
    "memory": ["recall", "remember", "context", "knowledge"],
    "delete": ["remove", "purge", "erase", "deletion"],
    "share": ["sharing", "invite", "access", "permission"],
    "privacy": ["private", "workspace", "isolation", "access"],
    "customer": ["user", "client", "account"],
    "meeting": ["call", "sync", "discussion", "notes"],
    "price": ["pricing", "cost", "plan", "tier"],
    "database": ["postgres", "storage", "db", "sql"],
    "postgres": ["database", "sql", "pgvector"],
}


# bidirectional expansion: "erase" should reach "delete" too
EXPAND: dict[str, set[str]] = {}
for _k, _vs in SYNONYMS.items():
    EXPAND.setdefault(_k, set()).update(_vs)
    for _v in _vs:
        EXPAND.setdefault(_v, set()).add(_k)


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOP and len(t) > 1]


def embed(text: str) -> list[float]:
    """Deterministic signed hashing embedding with synonym expansion."""
    vec = [0.0] * DIM
    counts = Counter(tokenize(text))
    for tok, c in counts.items():
        weight = 1.0 + math.log(c)
        for term, w in [(tok, weight)] + [(s, weight * 0.55) for s in EXPAND.get(tok, [])]:
            h = int(hashlib.md5(term.encode()).hexdigest()[:8], 16)
            vec[h % DIM] += w if (h >> 8) % 2 == 0 else -w
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def clean_text(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw).strip()
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", text)  # redact emails on ingest
    return text


def extract_entities(text: str) -> list[str]:
    caps = re.findall(r"\b(?:[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+|[A-Z]{2,})\b", text)
    tags = re.findall(r"#(\w+)", text)
    seen, out = set(), []
    for e in caps + tags:
        k = e.lower()
        if k not in seen:
            seen.add(k)
            out.append(e)
    return out[:12]


MONTHS = "january february march april may june july august september october november december".split()
# attribute keyword -> canonical attribute; value = month / number / status nearby
ATTRIBUTES = {
    "launch": "launch", "release": "launch", "ship": "launch", "rollout": "launch",
    "deadline": "deadline", "due": "deadline",
    "price": "price", "pricing": "price", "cost": "price",
    "team": "team_size", "members": "team_size", "seats": "seats",
    "owner": "owner", "status": "status",
}
STATUS_WORDS = ["blocked", "done", "shipped", "cancelled", "paused", "active", "delayed"]


def extract_facts(body: str, entities: list[str]) -> list[dict]:
    """Extract (entity, attribute, value) facts. Deterministic stand-in
    for an LLM extractor; same interface, testable offline."""
    low = body.lower()
    if not entities:
        return []  # no named entity -> no belief to revise (avoids false conflicts)
    entity = entities[0]
    facts, seen = [], set()
    for kw, attr in ATTRIBUTES.items():
        if not re.search(rf"\b{kw}\b", low):
            continue
        value = None
        if attr in ("launch", "deadline"):
            m = next((mo for mo in MONTHS if re.search(rf"\b{mo}\b", low)), None)
            value = m
        if value is None and attr == "status":
            value = next((w for w in STATUS_WORDS if re.search(rf"\b{w}\b", low)), None)
        if value is None:
            m = re.search(r"\$\s?(\d[\d,]*)", body) or re.search(r"\b(\d[\d,]*)\b", body)
            value = m.group(1).replace(",", "") if m else None
        if value and (entity.lower(), attr) not in seen:
            seen.add((entity.lower(), attr))
            facts.append({"entity": entity, "attribute": attr, "value": str(value)})
    return facts


@dataclass
class Memory:
    id: str
    workspace: str
    title: str
    body: str
    tags: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    source: str = "manual"
    created_at: float = field(default_factory=time.time)


class MemoryStore:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS memories(
              id TEXT PRIMARY KEY, workspace TEXT NOT NULL, title TEXT,
              body TEXT, tags TEXT, entities TEXT, source TEXT,
              content_hash TEXT, embedding TEXT, created_at REAL,
              deleted_at REAL);
            CREATE INDEX IF NOT EXISTS idx_mem_ws ON memories(workspace, deleted_at);
            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
              USING fts5(id UNINDEXED, title, body, tags);
            CREATE TABLE IF NOT EXISTS links(
              a TEXT, b TEXT, relation TEXT, PRIMARY KEY(a,b,relation));
            CREATE TABLE IF NOT EXISTS shares(
              token_hash TEXT PRIMARY KEY, workspace TEXT, memory_id TEXT,
              expires_at REAL, revoked INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS facts(
              memory_id TEXT, workspace TEXT, entity TEXT,
              attribute TEXT, value TEXT);
            CREATE TABLE IF NOT EXISTS contradictions(
              id TEXT PRIMARY KEY, workspace TEXT, entity TEXT, attribute TEXT,
              old_memory TEXT, new_memory TEXT, old_value TEXT,
              new_value TEXT, detected_at REAL);
            """
        )
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(memories)")]
        if "superseded_by" not in cols:
            self.db.execute("ALTER TABLE memories ADD COLUMN superseded_by TEXT")
        self.db.commit()

    # ---- ingestion: messy -> clean, linked memory -------------------
    def add(self, workspace: str, raw: str, title: str = "", source: str = "manual") -> dict:
        body = clean_text(raw)
        if not body:
            raise ValueError("empty memory")
        content_hash = hashlib.sha256(f"{workspace}:{body.lower()}".encode()).hexdigest()
        row = self.db.execute(
            "SELECT id FROM memories WHERE content_hash=? AND deleted_at IS NULL",
            (content_hash,),
        ).fetchone()
        if row:
            return {"id": row["id"], "deduplicated": True}
        entities = extract_entities(body)
        tags = sorted({t.lower() for t in re.findall(r"#(\w+)", body)})
        title = title or (body[:64] + ("…" if len(body) > 64 else ""))
        mid = uuid.uuid4().hex[:12]
        self.db.execute(
            "INSERT INTO memories(id,workspace,title,body,tags,entities,source,"
            "content_hash,embedding,created_at,deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,NULL)",
            (mid, workspace, title, body, json.dumps(tags), json.dumps(entities),
             source, content_hash, json.dumps(embed(title + " " + body)), time.time()),
        )
        self.db.execute("INSERT INTO memories_fts VALUES (?,?,?,?)",
                        (mid, title, body, " ".join(tags)))
        # auto-link to memories sharing an entity, same workspace only
        linked = []
        for other in self.db.execute(
            "SELECT id, entities FROM memories WHERE workspace=? AND id!=? AND deleted_at IS NULL",
            (workspace, mid),
        ):
            shared = set(e.lower() for e in entities) & set(
                e.lower() for e in json.loads(other["entities"]))
            if shared:
                self.db.execute("INSERT OR IGNORE INTO links VALUES (?,?,?)",
                                (mid, other["id"], "shares:" + sorted(shared)[0]))
                linked.append(other["id"])
        # ---- belief revision: extract facts, detect contradictions --
        facts = extract_facts(body, entities)
        conflicts = []
        for f in facts:
            self.db.execute("INSERT INTO facts VALUES (?,?,?,?,?)",
                            (mid, workspace, f["entity"], f["attribute"], f["value"]))
            for old in self.db.execute(
                "SELECT f.memory_id, f.value FROM facts f JOIN memories m ON m.id=f.memory_id "
                "WHERE f.workspace=? AND lower(f.entity)=lower(?) AND f.attribute=? "
                "AND f.memory_id!=? AND m.deleted_at IS NULL "
                "AND (m.superseded_by IS NULL OR m.superseded_by=?)",
                (workspace, f["entity"], f["attribute"], mid, mid)):
                if old["value"] != f["value"]:
                    self.db.execute(
                        "UPDATE memories SET superseded_by=? WHERE id=?", (mid, old["memory_id"]))
                    self.db.execute("INSERT OR IGNORE INTO links VALUES (?,?,?)",
                                    (mid, old["memory_id"], f"supersedes:{f['attribute']}"))
                    cid = uuid.uuid4().hex[:12]
                    self.db.execute(
                        "INSERT INTO contradictions VALUES (?,?,?,?,?,?,?,?,?)",
                        (cid, workspace, f["entity"], f["attribute"], old["memory_id"],
                         mid, old["value"], f["value"], time.time()))
                    conflicts.append({"entity": f["entity"], "attribute": f["attribute"],
                                      "old_value": old["value"], "new_value": f["value"],
                                      "superseded_memory": old["memory_id"]})
        self.db.commit()
        return {"id": mid, "title": title, "tags": tags, "entities": entities,
                "linked_to": linked, "deduplicated": False,
                "facts": facts, "contradictions": conflicts}

    # ---- hybrid search ----------------------------------------------
    def _rows(self, workspace: str, include_superseded: bool = False):
        q = "SELECT * FROM memories WHERE workspace=? AND deleted_at IS NULL"
        if not include_superseded:
            q += " AND superseded_by IS NULL"
        return self.db.execute(q, (workspace,)).fetchall()

    def search(self, workspace: str, query: str, k: int = 5, mode: str = "hybrid",
               include_superseded: bool = False) -> list[dict]:
        rows = {r["id"]: r for r in self._rows(workspace, include_superseded)}
        if not rows or not query.strip():
            return []
        # keyword ranking (FTS5 BM25)
        kw_rank: dict[str, int] = {}
        terms = tokenize(query)
        if terms:
            match = " OR ".join(f'"{t}"' for t in terms)
            try:
                hits = self.db.execute(
                    "SELECT id FROM memories_fts WHERE memories_fts MATCH ? "
                    "ORDER BY bm25(memories_fts) LIMIT 50", (match,)).fetchall()
                for i, h in enumerate(hits):
                    if h["id"] in rows:
                        kw_rank[h["id"]] = i + 1
            except sqlite3.OperationalError:
                pass
        # vector ranking
        qvec = embed(query)
        vec_scores = {mid: cosine(qvec, json.loads(r["embedding"]))
                      for mid, r in rows.items()}
        vec_order = sorted(vec_scores, key=vec_scores.get, reverse=True)
        vec_rank = {mid: i + 1 for i, mid in enumerate(vec_order)}

        def rrf(mid: str) -> float:
            # score fusion: vector cosine carries magnitude, keyword
            # rank adds a bounded bonus (tuned on benchmark.py)
            bonus = 0.05 / kw_rank[mid] if mid in kw_rank else 0.0
            return vec_scores[mid] + bonus

        if mode == "keyword":
            order = sorted(kw_rank, key=kw_rank.get)
        elif mode == "vector":
            order = vec_order
        else:
            order = sorted(rows, key=rrf, reverse=True)
        out = []
        for mid in order[:k]:
            r = rows[mid]
            out.append({
                "id": mid, "title": r["title"], "body": r["body"],
                "tags": json.loads(r["tags"]), "entities": json.loads(r["entities"]),
                "score": round(rrf(mid), 5),
                "superseded": r["superseded_by"] is not None,
                "confidence": round(math.exp(-max(0.0, time.time() - r["created_at"]) / (180 * 86400)), 3),
                "keyword_rank": kw_rank.get(mid),
                "vector_rank": vec_rank[mid],
                "vector_score": round(vec_scores[mid], 4),
            })
        return out

    # ---- privacy: sharing, deletion, export -------------------------
    def share(self, workspace: str, memory_id: str, ttl_seconds: int = 3600) -> str:
        row = self.db.execute(
            "SELECT id FROM memories WHERE id=? AND workspace=? AND deleted_at IS NULL",
            (memory_id, workspace)).fetchone()
        if not row:
            raise KeyError("memory not found in workspace")
        token = secrets.token_urlsafe(24)
        self.db.execute("INSERT INTO shares VALUES (?,?,?,?,0)",
                        (hashlib.sha256(token.encode()).hexdigest(), workspace,
                         memory_id, time.time() + ttl_seconds))
        self.db.commit()
        return token  # only the hash is stored

    def read_shared(self, token: str) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM shares WHERE token_hash=? AND revoked=0 AND expires_at>?",
            (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
        if not row:
            return None
        m = self.db.execute(
            "SELECT id,title,body,tags FROM memories WHERE id=? AND deleted_at IS NULL",
            (row["memory_id"],)).fetchone()
        return dict(m) if m else None

    def revoke_share(self, token: str) -> bool:
        cur = self.db.execute(
            "UPDATE shares SET revoked=1 WHERE token_hash=?",
            (hashlib.sha256(token.encode()).hexdigest(),))
        self.db.commit()
        return cur.rowcount > 0

    def delete(self, workspace: str, memory_id: str, purge: bool = False) -> bool:
        if purge:
            cur = self.db.execute(
                "DELETE FROM memories WHERE id=? AND workspace=?", (memory_id, workspace))
            self.db.execute("DELETE FROM memories_fts WHERE id=?", (memory_id,))
            self.db.execute("DELETE FROM links WHERE a=? OR b=?", (memory_id, memory_id))
            self.db.execute("DELETE FROM shares WHERE memory_id=?", (memory_id,))
        else:
            cur = self.db.execute(
                "UPDATE memories SET deleted_at=? WHERE id=? AND workspace=? AND deleted_at IS NULL",
                (time.time(), memory_id, workspace))
        self.db.commit()
        return cur.rowcount > 0

    def export(self, workspace: str) -> dict:
        mems = [dict(r) for r in self._rows(workspace)]
        for m in mems:
            m.pop("embedding", None)
            m.pop("content_hash", None)
            m["tags"] = json.loads(m["tags"])
            m["entities"] = json.loads(m["entities"])
        ids = {m["id"] for m in mems}
        links = [dict(r) for r in self.db.execute("SELECT * FROM links")
                 if r["a"] in ids and r["b"] in ids]
        return {"workspace": workspace, "exported_at": time.time(),
                "memories": mems, "links": links}

    # ---- belief revision: what do we believe, and why? -------------
    def beliefs(self, workspace: str) -> list[dict]:
        """Current (non-superseded) facts, newest first."""
        return [dict(r) for r in self.db.execute(
            "SELECT f.entity, f.attribute, f.value, f.memory_id, m.title, m.created_at "
            "FROM facts f JOIN memories m ON m.id=f.memory_id "
            "WHERE f.workspace=? AND m.deleted_at IS NULL AND m.superseded_by IS NULL "
            "ORDER BY m.created_at DESC", (workspace,))]

    def contradictions(self, workspace: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM contradictions WHERE workspace=? ORDER BY detected_at DESC",
            (workspace,))]

    def explain(self, workspace: str, memory_id: str) -> dict:
        """Provenance chain: what this memory superseded / was superseded by."""
        m = self.db.execute(
            "SELECT id,title,body,created_at,superseded_by FROM memories "
            "WHERE id=? AND workspace=?", (memory_id, workspace)).fetchone()
        if not m:
            raise KeyError("memory not found in workspace")
        chain, cur, seen = [], m, set()
        while cur and cur["id"] not in seen:
            seen.add(cur["id"])
            chain.append({"id": cur["id"], "title": cur["title"],
                          "created_at": cur["created_at"],
                          "superseded_by": cur["superseded_by"]})
            cur = self.db.execute(
                "SELECT id,title,body,created_at,superseded_by FROM memories WHERE id=?",
                (cur["superseded_by"],)).fetchone() if cur["superseded_by"] else None
        return {"memory": dict(m), "chain": chain,
                "facts": [dict(r) for r in self.db.execute(
                    "SELECT entity,attribute,value FROM facts WHERE memory_id=?", (memory_id,))],
                "contradictions": [dict(r) for r in self.db.execute(
                    "SELECT * FROM contradictions WHERE old_memory=? OR new_memory=?",
                    (memory_id, memory_id))]}

    def stale(self, workspace: str, max_age_days: float = 90) -> list[dict]:
        """Active memories with volatile facts older than the threshold."""
        cutoff = time.time() - max_age_days * 86400
        return [dict(r) for r in self.db.execute(
            "SELECT DISTINCT m.id, m.title, m.created_at FROM memories m "
            "JOIN facts f ON f.memory_id=m.id WHERE m.workspace=? "
            "AND m.deleted_at IS NULL AND m.superseded_by IS NULL AND m.created_at<?",
            (workspace, cutoff))]

    def stats(self, workspace: str) -> dict:
        rows = self._rows(workspace)
        return {"workspace": workspace, "memories": len(rows),
                "contradictions": self.db.execute(
                    "SELECT COUNT(*) c FROM contradictions WHERE workspace=?", (workspace,)
                ).fetchone()["c"],
                "links": self.db.execute(
                    "SELECT COUNT(*) c FROM links WHERE a IN "
                    "(SELECT id FROM memories WHERE workspace=?)", (workspace,)
                ).fetchone()["c"]}
