from pathlib import Path
import tempfile
import unittest

from cortexstate import Memory, Scope


class SearchCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memory = Memory(Path(self.tmp.name) / "cache.db")
        self.scope = Scope("acme", "alice")

    def ids(self, query, **options):
        return [hit["id"] for hit in self.memory.search(query, scope=self.scope, **options)]

    def test_updated_text_is_searched_not_the_cached_old_text(self):
        fact = self.memory.add("Alice prefers coffee", scope=self.scope)
        self.assertEqual(self.ids("coffee"), [fact["id"]])  # warms the cache
        self.memory.update(fact["id"], "Alice now prefers tea", scope=self.scope, expected_revision=1)
        self.assertEqual(self.ids("coffee"), [])
        self.assertEqual(self.ids("tea"), [fact["id"]])

    def test_deleted_facts_disappear_and_new_ones_do_not_inherit_cache_entries(self):
        first = self.memory.add("Alice prefers coffee", scope=self.scope)
        self.assertEqual(self.ids("coffee"), [first["id"]])
        self.memory.delete(first["id"], scope=self.scope, expected_revision=1)
        second = self.memory.add("Bob prefers cocoa", scope=self.scope)
        self.assertEqual(self.ids("coffee"), [])
        self.assertEqual(self.ids("cocoa"), [second["id"]])

    def test_metadata_filters_and_returned_metadata_survive_lazy_decoding(self):
        a = self.memory.add("Alice prefers tea", scope=self.scope, metadata={"kind": "preference", "n": 1})
        self.memory.add("Alice prefers tea at night", scope=self.scope, metadata={"kind": "habit"})
        hits = self.memory.search("tea", scope=self.scope, metadata={"kind": "preference"})
        self.assertEqual([hit["id"] for hit in hits], [a["id"]])
        self.assertEqual(hits[0]["metadata"], {"kind": "preference", "n": 1})
        self.assertEqual(len(self.memory.search("tea", scope=self.scope)), 2)
        self.assertEqual(self.memory.search("tea", scope=self.scope, metadata={"kind": "none"}), [])

    def test_cache_is_bounded(self):
        for index in range(5):
            self.memory.add(f"fact number {index}", scope=self.scope)
        self.memory._token_cache = {("x", i): [] for i in range(200_000)}
        self.assertEqual(len(self.memory.search("fact", scope=self.scope)), 5)
        self.assertLessEqual(len(self.memory._token_cache), 200_000)

    def test_both_rankings_agree_after_cached_searches(self):
        for text in ("red apple pie", "green apple tart", "blue berry pie"):
            self.memory.add(text, scope=self.scope)
        first = self.ids("apple pie", ranking="bm25")
        self.assertEqual(self.ids("apple pie", ranking="bm25"), first)
        self.assertEqual(len(self.ids("apple pie", ranking="overlap")), 3)


if __name__ == "__main__":
    unittest.main()
