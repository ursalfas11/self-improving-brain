"""Guard rails of the nightly run: a red gate locks the learning, the recall threshold moves in small steps it can
take back, commit titles say what changed, large notes split without losing a line, and a split note ranks as one.

No LLM anywhere: `nightly.run` has no `llm_cmd` here.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _sandbox  # noqa: E402,F401  (first: a throwaway home)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_brain import VaultCase  # noqa: E402

from self_improving_brain import care, gate, github_refs, hooks, journal, metrics, nightly  # noqa: E402
from self_improving_brain.notes import Library  # noqa: E402
from self_improving_brain.search import Index  # noqa: E402
from self_improving_brain.util import append_jsonl, host  # noqa: E402

DEAD = "---\nname: broken\ndescription: a note with a dead link\n---\n# broken\n\nSee [[nowhere-at-all]].\n"
LINE = "Line {i} of {n}: the deploy runner keeps its cache for {i} hours under /srv/cache-{n}.\n"


def _iso(minutes: float) -> str:
    return (dt.datetime.now() + dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")


class TestGateLock(VaultCase):
    def test_a_red_gate_locks_the_learning_but_not_the_upkeep(self):
        self.note("broken.md", DEAD)
        rep = nightly.run(self.v)
        s = rep["steps"]
        self.assertEqual(s["locked"]["causes"], ["dead_link"])
        for name in ("adopt", "autotune"):
            self.assertNotIn(name, s, f"{name} must not run on a red vault")
        for name in ("learn", "curate", "care", "cache", "lint"):
            self.assertIn(name, s, f"{name} goes on")
        self.assertTrue(any(x.startswith("learning locked tonight") and "dead_link" in x for x in rep["attention"]))
        self.assertTrue(nightly.summary(rep).split(" · ", 1)[1].startswith("learning locked"))

    def test_green_learns_and_a_quick_run_is_never_locked(self):
        rep = nightly.run(self.v)
        self.assertNotIn("locked", rep["steps"])
        self.assertIn("adopt", rep["steps"])
        self.note("broken.md", DEAD)
        self.assertNotIn("locked", nightly.run(self.v, quick=True)["steps"])

    def test_every_session_says_it_from_the_third_red_night(self):
        red = {"red": True, "causes": ["dead_link"], "count": 1, "line": "x"}
        for _ in range(2):
            gate.book(self.v, red)
        self.assertEqual(gate.session_line(self.v), "")
        gate.book(self.v, red)
        line = gate.session_line(self.v)
        self.assertIn("red for 3 nights", line)
        self.assertIn("nothing new is learned", line)
        out = hooks.session_start(self.v, {"session_id": "s-gate", "source": "startup"})
        self.assertIn("red for 3 nights", json.dumps(out, ensure_ascii=False))
        gate.book(self.v, {"red": False, "causes": [], "count": 0, "line": ""})
        self.assertEqual(gate.session_line(self.v), "")


class TestAutotune(VaultCase):
    def prompts(self, n: int, read: int, minutes: float, tag: str) -> None:
        """n prompts with one injection each, `read` of them read in the same session."""
        p = self.v.path("events", f"{host()}.jsonl")
        for i in range(n):
            s = f"{tag}-{i}"
            append_jsonl(p, {"t": _iso(minutes), "k": "recall", "session": s, "notes": [f"note-{tag}-{i}"]})
            if i < read:
                append_jsonl(p, {"t": _iso(minutes), "k": "read", "session": s, "note": f"note-{tag}-{i}"})

    def test_a_step_is_small_bounded_and_in_the_journal(self):
        self.prompts(40, 10, -60 * 24, "a")  # precision 25 %: up
        self.v.set("recall_threshold", 4.0)
        self.assertIn("4.0 -> 4.6", metrics.autotune(self.v))
        e = journal.recent(self.v)[0]
        self.assertEqual((e["kind"], e["before"], e["after"]), ("tune", 4.0, 4.6))
        self.assertIn("recall threshold 4.0 → 4.6", " ".join(journal.describe(e)))
        st = json.loads(self.v.path("state", metrics.TUNE_STATE).read_text())
        st["last"]["judged"] = "kept"  # judged: the next step may come
        self.v.path("state", metrics.TUNE_STATE).write_text(json.dumps(st))
        self.v.set("recall_threshold", 15.0)
        metrics.autotune(self.v)
        self.assertEqual(float(self.v.get("recall_threshold")), 16.5, "never more than TUNE_STEP_MAX a night")
        self.v.path("state", metrics.TUNE_STATE).unlink()
        self.v.set("recall_threshold", 19.5)
        metrics.autotune(self.v)
        self.assertEqual(float(self.v.get("recall_threshold")), 20.0, "never past the bound")

    def test_undo_takes_the_step_back_and_the_night_rests_in_that_direction(self):
        self.prompts(40, 10, -60 * 24, "a")
        self.v.set("recall_threshold", 4.0)
        metrics.autotune(self.v)
        e = journal.recent(self.v)[0]
        self.assertIn("4.0 again", journal.undo(self.v, e["id"]))
        self.assertEqual(float(self.v.get("recall_threshold")), 4.0)
        self.assertIsNone(metrics.autotune(self.v), "no step up again for a week")

    def test_a_step_that_made_recall_worth_less_is_taken_back(self):
        self.prompts(40, 10, -60 * 24, "a")
        self.v.set("recall_threshold", 4.0)
        metrics.autotune(self.v)
        self.assertIsNone(metrics.autotune(self.v), "still watching: no step on top of a step")
        self.prompts(40, 2, 1, "b")  # after the step: far fewer reads per prompt
        out = metrics.autotune(self.v)
        self.assertIn("taken back", out)
        self.assertEqual(float(self.v.get("recall_threshold")), 4.0)
        e = journal.recent(self.v)[0]
        self.assertTrue(e.get("auto"))
        self.assertEqual(journal.describe(e)[0], "threshold taken back")
        self.assertIsNone(metrics.autotune(self.v), "rests: no step up for a week")

    def test_a_step_that_held_is_kept(self):
        self.prompts(40, 10, -60 * 24, "a")
        self.v.set("recall_threshold", 4.0)
        metrics.autotune(self.v)
        self.prompts(40, 30, 1, "b")
        metrics.autotune(self.v)
        st = json.loads(self.v.path("state", metrics.TUNE_STATE).read_text())
        self.assertEqual(st["last"]["judged"], "kept")
        self.assertEqual(float(self.v.get("recall_threshold")), 4.6)


class TestCommitTitle(VaultCase):
    def test_the_title_names_notes_then_kinds_never_the_machine_twice(self):
        t = nightly.commit_title("brain: nightly", [".brain/events/laptop.jsonl", "30-resources/deploy-runner.md",
                                                    ".brain/journal/laptop.jsonl", "INDEX.md"], machine="laptop")
        self.assertEqual(t, "brain: nightly · laptop · deploy-runner, learning data, journal, index (INDEX.md)")
        many = nightly.commit_title("brain: sync", [f"n{i}.md" for i in range(5)], machine="laptop")
        self.assertEqual(many, "brain: sync · laptop · n0, n1, n2, +2")
        self.assertEqual(nightly.commit_title("brain: sync", [".brain/events/laptop.jsonl"], machine="laptop"),
                         "brain: sync · laptop · learning data")

    def test_sync_commits_with_that_title(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.v.set("git_owned", True)
        self.assertEqual(nightly.sync(self.v, "brain: sync"), "committed (no remote)")  # the vault as it came
        self.note("30-resources/deploy-runner.md", "---\ndescription: d\n---\n# Deploy runner\n\nSee [[hub-brain]].\n")
        self.assertEqual(nightly.sync(self.v, "brain: sync"), "committed (no remote)")
        subject = subprocess.run(["git", "-C", str(self.root), "log", "-1", "--format=%s"], capture_output=True,
                                 text=True).stdout.strip()
        self.assertTrue(subject.startswith("brain: sync · "), subject)
        self.assertIn("deploy-runner", subject)


class TestSplitMore(VaultCase):
    def one_big_section(self):
        body = "## 1. Runner\n\n" + "".join(LINE.format(i=i, n=1) for i in range(1300)) + "\n"
        body += "## 2. Cache\n\n" + "".join(LINE.format(i=i, n=2) for i in range(60)) + "\n"
        return self.note("30-resources/deploy-runner.md", "---\ndescription: The deploy runner\n---\n# Deploy runner\n\n"
                                                         "How it runs. Part of [[hub-brain]].\n\n" + body)

    def test_a_section_larger_than_a_part_is_cut_and_continued(self):
        p = self.one_big_section()
        old = p.read_text(encoding="utf-8")
        linker = self.note("30-resources/runbook.md", "---\ndescription: runbook\n---\n# Runbook\n\n"
                                                      "See [[deploy-runner#2. Cache|the cache]]. Part of [[hub-brain]].\n")
        link_before = linker.read_text(encoding="utf-8")
        self.assertEqual([n.name for n in care.split_candidates(Library(self.root))], ["deploy-runner"])
        self.assertEqual(care.run(self.v)["fixed"], ["split deploy-runner"])
        parts = sorted(self.root.glob("30-resources/deploy-runner-*.md"))
        self.assertGreaterEqual(len(parts), 2)
        texts = {q.stem: q.read_text(encoding="utf-8") for q in parts}
        self.assertTrue(any("## 1. Runner (continued)" in x for x in texts.values()))
        every = p.read_text(encoding="utf-8") + "".join(texts.values())
        for line in old.split("\n")[4:]:
            if line.strip():
                self.assertIn(line, every)
        holder = next(k for k, x in texts.items() if "\n## 2. Cache" in x)
        self.assertIn(f"[[{holder}#2. Cache|the cache]]", linker.read_text(encoding="utf-8"))
        e = journal.recent(self.v)[0]
        self.assertEqual(e["relinked"][0]["path"], "30-resources/runbook.md")
        journal.undo(self.v, e["id"])
        self.assertEqual(p.read_text(encoding="utf-8"), old)
        self.assertEqual(linker.read_text(encoding="utf-8"), link_before, "the link points to the note again")

    def test_what_fits_one_part_is_packed_into_two(self):
        body = "# T\n\n" + "".join(f"## S{k}\n\n" + "x" * 120 + "\n\n" for k in range(4))
        pre, packs = care._plan(body, budget=200)
        self.assertEqual(len(packs), 2)
        self.assertEqual([len(p) for p in packs], [2, 2])

    def test_a_callout_and_a_code_block_are_never_cut(self):
        lines = ["## S", "", "> [!note]", "> one", "> two", "", "```", "- not a list item", "", "x", "```", "", "- item"]
        blocks = care._blocks(lines[1:], lambda l, p: l.startswith("- ") or bool(l.strip() and not p.strip()))
        joined = ["\n".join(b) for b in blocks]
        self.assertTrue(any("> [!note]\n> one\n> two" in b for b in joined))
        self.assertTrue(any("```\n- not a list item\n\nx\n```" in b for b in joined))


class TestFamily(VaultCase):
    def family(self):
        self.note("30-resources/handbook.md", "---\ndescription: The handbook\n---\n# Handbook\n\nParts: "
                                              "[[handbook-a]], [[handbook-b]]. Part of [[hub-brain]].\n")
        for k in ("a", "b"):
            self.note(f"30-resources/handbook-{k}.md",
                      f"---\ndescription: Handbook part {k}\npart_of: handbook\n---\n# Handbook — {k}\n\n"
                      f"Part of [[handbook]].\n\n## Rotation {k}\n\nThe signing key rotation runs every quarter.\n")
        self.note("30-resources/handbook-a-x.md", "---\ndescription: deeper\npart_of: handbook-a\n---\n# x\n\n"
                                                  "Part of [[handbook-a]].\n")

    def test_family_climbs_to_the_note_that_is_no_part(self):
        self.family()
        lib = Library(self.root)
        self.assertEqual({lib.family(n) for n in ("handbook", "handbook-a", "handbook-b", "handbook-a-x")}, {"handbook"})
        self.assertEqual(lib.family("hub-brain"), "hub-brain")

    def test_a_family_ranks_as_one(self):
        self.family()
        hits = Index(Library(self.root)).score("signing key rotation quarter", fuzzy=False)
        fam = [h.note.name for h in hits if h.note.name.startswith("handbook")]
        self.assertEqual(len(fam), 1, fam)

    def test_a_part_read_after_its_note_was_offered_is_a_hit(self):
        self.family()
        p = self.v.path("events", f"{host()}.jsonl")
        append_jsonl(p, {"t": _iso(0), "k": "recall", "session": "s1", "notes": ["handbook"]})
        append_jsonl(p, {"t": _iso(0), "k": "read", "session": "s1", "note": "handbook-b"})
        self.assertEqual(metrics.recall_numbers(self.v)["hits"], 1)


class TestAttributiveOpen(unittest.TestCase):
    def said(self, line: str) -> str:
        i = line.index("api#1")
        return github_refs.open_at(line, i, i + len("api#1"))

    def test_open_that_describes_another_noun_says_nothing_about_the_reference(self):
        self.assertEqual(self.said("api#1 hat offene Fragen zum Schema"), "")
        self.assertEqual(self.said("api#1 has open questions about the schema"), "")
        self.assertEqual(self.said("api#1 ist offen"), "open")
        self.assertEqual(self.said("api#1 is still open"), "open")
        self.assertEqual(self.said("Offene Punkte: api#1"), "open", "before the reference it still speaks for it")
        self.assertEqual(self.said("open questions: api#1"), "open")


if __name__ == "__main__":
    unittest.main()
