-- The same design on Postgres (what Cnvrted's post describes):
-- hybrid keyword (tsvector) + vector (pgvector), fused with RRF,
-- workspace-scoped for privacy.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE workspaces (id uuid PRIMARY KEY, name text NOT NULL);

CREATE TABLE memories (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace   uuid NOT NULL REFERENCES workspaces(id),
  title       text NOT NULL,
  body        text NOT NULL,
  tags        text[] NOT NULL DEFAULT '{}',
  entities    text[] NOT NULL DEFAULT '{}',
  embedding   vector(1536),
  tsv         tsvector GENERATED ALWAYS AS
              (to_tsvector('english', title || ' ' || body)) STORED,
  content_hash text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  deleted_at  timestamptz,
  UNIQUE (workspace, content_hash)
);
CREATE INDEX memories_tsv_idx ON memories USING gin (tsv);
CREATE INDEX memories_emb_idx ON memories
  USING hnsw (embedding vector_cosine_ops);
CREATE INDEX memories_ws_idx ON memories (workspace) WHERE deleted_at IS NULL;

CREATE TABLE memory_links (
  a uuid REFERENCES memories(id), b uuid REFERENCES memories(id),
  relation text NOT NULL, PRIMARY KEY (a, b, relation)
);

CREATE TABLE shares (
  token_hash text PRIMARY KEY,           -- only the hash is stored
  workspace  uuid NOT NULL, memory_id uuid NOT NULL REFERENCES memories(id),
  expires_at timestamptz NOT NULL, revoked boolean NOT NULL DEFAULT false
);

-- Hybrid search with Reciprocal Rank Fusion, workspace-isolated:
--   WITH kw AS (
--     SELECT id, row_number() OVER (ORDER BY ts_rank(tsv, q) DESC) AS r
--     FROM memories, plainto_tsquery('english', $2) q
--     WHERE workspace = $1 AND deleted_at IS NULL AND tsv @@ q LIMIT 50),
--   vec AS (
--     SELECT id, row_number() OVER (ORDER BY embedding <=> $3) AS r
--     FROM memories
--     WHERE workspace = $1 AND deleted_at IS NULL LIMIT 50)
--   SELECT m.*, COALESCE(1.0/(60+kw.r),0) + COALESCE(1.0/(60+vec.r),0) AS score
--   FROM memories m
--   LEFT JOIN kw ON kw.id = m.id LEFT JOIN vec ON vec.id = m.id
--   WHERE m.workspace = $1 AND m.deleted_at IS NULL
--     AND (kw.id IS NOT NULL OR vec.id IS NOT NULL)
--   ORDER BY score DESC LIMIT $4;
