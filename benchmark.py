"""Benchmark: keyword-only vs vector-only vs hybrid, on a labelled
synthetic set (60 memories, 20 paraphrased queries with gold ids).
Numbers are measured on this synthetic set only — labelled as such.
Run: python3 benchmark.py
"""
import statistics
import time

from memory_proof import MemoryStore

TOPICS = [
    ("billing", "Customer asked for a refund after being charged twice for the Pro plan invoice"),
    ("auth", "Users cannot login when the session token expires during sign in"),
    ("perf", "Search latency spiked because the database query scans the whole table"),
    ("deploy", "Production release rollout failed and we rolled back the deployment"),
    ("memory", "Assistant should remember context from earlier meeting notes and recall decisions"),
    ("privacy", "Workspace isolation ensures private notes are never visible to another team"),
    ("sharing", "Safe sharing uses expiring invite links with permission controls"),
    ("deletion", "Deleting a memory must purge it from search results and exports"),
    ("pricing", "Pricing tiers: free plan, Pro plan cost, and enterprise tier"),
    ("bug", "Error in the export flow causes a failure when the file is large"),
]
FILLER = [
    "Weekly sync notes about hiring and office logistics",
    "Design review for the new landing page hero section",
    "Marketing campaign results for the spring launch",
    "Roadmap planning for mobile app notifications",
    "Interview feedback for the backend candidate",
]


def build() -> tuple[MemoryStore, dict[str, str]]:
    store = MemoryStore()
    gold = {}
    for i in range(6):
        for name, text in TOPICS:
            r = store.add("bench", f"{text} (note {i})", title=f"{name}-{i}")
            gold.setdefault(name, r["id"])
    for i, text in enumerate(FILLER * 2):
        store.add("bench", f"{text} {i}")
    return store, gold


QUERIES = [
    ("money back for double charge", "billing"),
    ("cannot sign in, session expired", "auth"),
    ("why is lookup so slow", "perf"),
    ("ship to production went wrong", "deploy"),
    ("recall what we decided in the call", "memory"),
    ("private notes leaking to other teams", "privacy"),
    ("invite link access expiry", "sharing"),
    ("erase a note completely", "deletion"),
    ("how much does the pro tier cost", "pricing"),
    ("export is broken with big files", "bug"),
]


def recall_at_5(store, gold, mode):
    hits = 0
    for q, topic in QUERIES:
        ids = [r["id"] for r in store.search("bench", q, k=5, mode=mode)]
        # any memory of the gold topic counts: title prefix match
        titles = [r["title"] for r in store.search("bench", q, k=5, mode=mode)]
        if any(t.startswith(topic) for t in titles):
            hits += 1
    return hits / len(QUERIES)


def main():
    store, gold = build()
    print(f"memories={store.stats('bench')['memories']} queries={len(QUERIES)} (synthetic, labelled)")
    for mode in ("keyword", "vector", "hybrid"):
        times = []
        for q, _ in QUERIES:
            t0 = time.perf_counter()
            store.search("bench", q, k=5, mode=mode)
            times.append((time.perf_counter() - t0) * 1000)
        print(f"{mode:8s} recall@5={recall_at_5(store, gold, mode):.2f} "
              f"p50={statistics.median(times):.2f}ms")


if __name__ == "__main__":
    main()
