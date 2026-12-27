import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from memory_proof import MemoryStore  # noqa: E402
import mcp_server  # noqa: E402


class TestMemory(unittest.TestCase):
    def setUp(self):
        self.s = MemoryStore()
        self.s.add("team-a", "Customer asked for a refund after double charge #billing")
        self.s.add("team-a", "Login fails when session token expires #auth")
        self.s.add("team-b", "Secret roadmap: launch pricing tiers in March")

    def test_hybrid_finds_paraphrase(self):
        hits = self.s.search("team-a", "money back for charge")
        self.assertIn("refund", hits[0]["body"])

    def test_workspace_isolation(self):
        hits = self.s.search("team-a", "secret roadmap pricing")
        self.assertTrue(all("Secret" not in h["body"] for h in hits))

    def test_dedupe_and_redaction(self):
        r = self.s.add("team-a", "Customer asked for a refund after double charge #billing")
        self.assertTrue(r["deduplicated"])
        r2 = self.s.add("team-a", "Mail me at a@b.com about Acme Corp deal")
        exp = self.s.export("team-a")
        body = [m["body"] for m in exp["memories"] if m["id"] == r2["id"]][0]
        self.assertIn("[email]", body)
        self.assertIn("Acme Corp", r2["entities"])

    def test_auto_link_shared_entity(self):
        self.s.add("team-a", "Acme Corp signed the contract")
        r = self.s.add("team-a", "Acme Corp asked about export")
        self.assertTrue(r["linked_to"])

    def test_share_revoke_expire(self):
        mid = self.s.search("team-a", "refund")[0]["id"]
        tok = self.s.share("team-a", mid, ttl_seconds=60)
        self.assertIsNotNone(self.s.read_shared(tok))
        self.s.revoke_share(tok)
        self.assertIsNone(self.s.read_shared(tok))
        tok2 = self.s.share("team-a", mid, ttl_seconds=-1)
        self.assertIsNone(self.s.read_shared(tok2))

    def test_delete_and_purge(self):
        mid = self.s.search("team-a", "login session")[0]["id"]
        self.assertTrue(self.s.delete("team-a", mid))
        self.assertFalse(any(h["id"] == mid for h in self.s.search("team-a", "login")))
        self.assertTrue(self.s.delete("team-a", mid, purge=True))
        self.assertFalse(self.s.delete("team-b", mid))  # wrong workspace

    def test_export_excludes_deleted_and_embeddings(self):
        exp = self.s.export("team-a")
        self.assertEqual(exp["workspace"], "team-a")
        self.assertTrue(all("embedding" not in m for m in exp["memories"]))

    def test_mcp_tools(self):
        store = MemoryStore()
        resp = mcp_server.handle(store, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = [t["name"] for t in resp["result"]["tools"]]
        self.assertIn("memory_search", names)
        mcp_server.handle(store, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "memory_add",
                                             "arguments": {"workspace": "w", "text": "hello memory"}}})
        resp = mcp_server.handle(store, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                         "params": {"name": "memory_search",
                                                    "arguments": {"workspace": "w", "query": "hello"}}})
        out = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(len(out), 1)


    def test_belief_revision_supersedes_contradiction(self):
        s = MemoryStore()
        old = s.add("w", "Acme Corp launch is in March, price is $49")
        new = s.add("w", "Acme Corp launch moved to April, price is $59")
        self.assertEqual(len(new["contradictions"]), 2)
        beliefs = {(b["attribute"], b["value"]) for b in s.beliefs("w")}
        self.assertEqual(beliefs, {("launch", "april"), ("price", "59")})
        hits = s.search("w", "Acme Corp launch price")
        self.assertTrue(all(h["id"] != old["id"] for h in hits))
        self.assertEqual(len(s.search("w", "Acme Corp launch", include_superseded=True)), 2)
        chain = s.explain("w", old["id"])["chain"]
        self.assertEqual(chain[-1]["id"], new["id"])

    def test_no_false_contradiction_same_value_or_other_workspace(self):
        s = MemoryStore()
        s.add("w", "Acme Corp launch is in March")
        r = s.add("w", "Acme Corp launch confirmed for March")
        self.assertEqual(r["contradictions"], [])
        r2 = s.add("other", "Acme Corp launch is in June")
        self.assertEqual(r2["contradictions"], [])
        self.assertEqual(len(s.beliefs("w")), 2)

    def test_mcp_belief_tools(self):
        store = MemoryStore()
        store.add("w", "Acme Corp price is $49")
        store.add("w", "Acme Corp price is $59")
        resp = mcp_server.handle(store, {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
            "params": {"name": "memory_contradictions", "arguments": {"workspace": "w"}}})
        out = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(out[0]["old_value"], "49")


if __name__ == "__main__":
    unittest.main()
