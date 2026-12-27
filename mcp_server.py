"""MCP server (stdio, JSON-RPC 2.0) exposing memory tools to AI assistants.

Tools: memory_add, memory_search, memory_delete, memory_export,
       memory_share, workspace_stats, memory_beliefs,
       memory_contradictions, memory_explain
Run:  python3 mcp_server.py [db_path]
"""
import json
import sys

from memory_proof import MemoryStore

TOOLS = [
    {"name": "memory_add", "description": "Add a memory to a workspace (cleaned, tagged, auto-linked).",
     "inputSchema": {"type": "object", "required": ["workspace", "text"],
                     "properties": {"workspace": {"type": "string"}, "text": {"type": "string"},
                                    "title": {"type": "string"}}}},
    {"name": "memory_search", "description": "Hybrid keyword+vector search within one workspace.",
     "inputSchema": {"type": "object", "required": ["workspace", "query"],
                     "properties": {"workspace": {"type": "string"}, "query": {"type": "string"},
                                    "k": {"type": "integer"},
                                    "mode": {"type": "string", "enum": ["hybrid", "keyword", "vector"]}}}},
    {"name": "memory_delete", "description": "Delete a memory (soft by default, purge=true erases).",
     "inputSchema": {"type": "object", "required": ["workspace", "memory_id"],
                     "properties": {"workspace": {"type": "string"}, "memory_id": {"type": "string"},
                                    "purge": {"type": "boolean"}}}},
    {"name": "memory_export", "description": "Export all memories and links of a workspace as JSON.",
     "inputSchema": {"type": "object", "required": ["workspace"],
                     "properties": {"workspace": {"type": "string"}}}},
    {"name": "memory_share", "description": "Create an expiring, revocable share token for one memory.",
     "inputSchema": {"type": "object", "required": ["workspace", "memory_id"],
                     "properties": {"workspace": {"type": "string"}, "memory_id": {"type": "string"},
                                    "ttl_seconds": {"type": "integer"}}}},
    {"name": "memory_beliefs", "description": "Current beliefs (non-superseded facts) in a workspace.",
     "inputSchema": {"type": "object", "required": ["workspace"],
                     "properties": {"workspace": {"type": "string"}}}},
    {"name": "memory_contradictions", "description": "Contradictions detected and resolved by supersession.",
     "inputSchema": {"type": "object", "required": ["workspace"],
                     "properties": {"workspace": {"type": "string"}}}},
    {"name": "memory_explain", "description": "Provenance chain for a memory: facts, supersession, contradictions.",
     "inputSchema": {"type": "object", "required": ["workspace", "memory_id"],
                     "properties": {"workspace": {"type": "string"}, "memory_id": {"type": "string"}}}},
    {"name": "workspace_stats", "description": "Count memories and links in a workspace.",
     "inputSchema": {"type": "object", "required": ["workspace"],
                     "properties": {"workspace": {"type": "string"}}}},
]


def call(store: MemoryStore, name: str, args: dict):
    if name == "memory_add":
        return store.add(args["workspace"], args["text"], args.get("title", ""), source="mcp")
    if name == "memory_search":
        return store.search(args["workspace"], args["query"], args.get("k", 5), args.get("mode", "hybrid"))
    if name == "memory_delete":
        return {"deleted": store.delete(args["workspace"], args["memory_id"], args.get("purge", False))}
    if name == "memory_export":
        return store.export(args["workspace"])
    if name == "memory_share":
        return {"token": store.share(args["workspace"], args["memory_id"], args.get("ttl_seconds", 3600))}
    if name == "memory_beliefs":
        return store.beliefs(args["workspace"])
    if name == "memory_contradictions":
        return store.contradictions(args["workspace"])
    if name == "memory_explain":
        return store.explain(args["workspace"], args["memory_id"])
    if name == "workspace_stats":
        return store.stats(args["workspace"])
    raise ValueError(f"unknown tool {name}")


def handle(store: MemoryStore, req: dict) -> dict | None:
    method, rid = req.get("method"), req.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "cnvrted-memory-proof", "version": "1.0.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        p = req["params"]
        try:
            out = call(store, p["name"], p.get("arguments", {}))
            result = {"content": [{"type": "text", "text": json.dumps(out)}], "isError": False}
        except Exception as e:  # surface as tool error, never crash the server
            result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def main() -> None:
    store = MemoryStore(sys.argv[1] if len(sys.argv) > 1 else "memory.db")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        resp = handle(store, json.loads(line))
        if resp is not None:
            print(json.dumps(resp), flush=True)


if __name__ == "__main__":
    main()
