"""Recall: BM25 over sections + what the brain has learned + the [[link]] graph.

Four signals, all local (the last two are fused onto the BM25 scale, see fuzzy.py and dense.py):
  1. BM25 on note sections (title and description weigh more).
  2. Learned terms: when the agent needed a note that recall did not offer, the words of that
     prompt get attached to the note. Next time the same kind of question finds it.
     Notes that are offered but never opened slowly lose weight (hit rate multiplier).
  3. Graph: the strongest hits pass a share of their score to linked notes, damped by
     1/sqrt(degree*degree) so heavily linked stubs do not pull in everything.
  4. Fuzzy: character 4-grams find word forms, compounds and typos that BM25 misses; optionally dense vectors
     from a local embedding model (never a service).

A split note and its parts are one family (Library.family) and rank as one: the best member stands for it, the
second best adds like a second section does. Otherwise the parts of one large note, which link to each other,
would fill the few places recall has, and the short note that lists them would rank on its list alone.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

from .config import Vault
from .fuzzy import FuzzyIndex, fuse, top as _top, CANDIDATES
from .notes import Library, Note, Section
from .util import load_json, terms

K1, B = 1.2, 0.75


@dataclass
class Hit:
    note: Note
    score: float
    section: Section | None
    why: str = ""


class Index:
    def __init__(self, lib: Library, learned: dict | None = None, fuzzy: "FuzzyIndex | None | bool" = True):
        self.lib = lib
        self.fuzzy = FuzzyIndex(lib) if fuzzy is True else (fuzzy or None)
        self.learned = learned or {}
        self.docs: list[tuple[str, int, Counter, int]] = []  # (note, section idx, tf, length)
        df: Counter = Counter()
        for name, n in lib.notes.items():
            head = terms(" ".join([n.title, n.description, " ".join(n.tags), name.replace("-", " ")]))
            secs = n.sections or [Section("(intro)", 2, n.body)]
            for i, s in enumerate(secs):
                tf = Counter(terms(s.body))
                for t in terms(s.title):
                    tf[t] += 2
                for t in head:
                    tf[t] += 2
                self.docs.append((name, i, tf, sum(tf.values()) or 1))
                df.update(tf.keys())
        self.N = max(1, len(self.docs))
        self.avg = sum(d[3] for d in self.docs) / self.N
        self.idf = {t: math.log(1 + (self.N - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        self.graph = lib.neighbors()

    def _idf(self, t: str) -> float:
        return self.idf.get(t, math.log(1 + self.N))

    def score(self, query: str, *, use_learned: bool = True, graph_beta: float = 0.3,
              seeds: int = 3, include_hubs: bool = True, fuzzy: bool = True, dense: Vault | None = None) -> list[Hit]:
        """Ranked hits. `fuzzy` fuses the 4-gram signal; `dense` (a Vault) also asks a local embedding model."""
        q = list(dict.fromkeys(terms(query)))
        if not q:
            return []
        per_note: dict[str, list[tuple[float, int]]] = {}
        for name, i, tf, ln in self.docs:
            s = 0.0
            for t in q:
                f = tf.get(t)
                if f:
                    s += self._idf(t) * f * (K1 + 1) / (f + K1 * (1 - B + B * ln / self.avg))
            if s > 0:
                per_note.setdefault(name, []).append((s, i))

        scores: dict[str, float] = {}
        best_sec: dict[str, int] = {}
        why: dict[str, str] = {}
        for name, lst in per_note.items():
            lst.sort(reverse=True)
            scores[name] = lst[0][0] + (0.2 * lst[1][0] if len(lst) > 1 else 0.0)
            best_sec[name] = lst[0][1]
            why[name] = "text"

        if use_learned and self.learned:
            for name, info in self.learned.items():
                if name not in self.lib.notes:
                    continue
                lt = info.get("terms", {})
                bonus = sum(self._idf(t) * 0.8 * min(lt[t], 3) for t in q if t in lt)
                if bonus:
                    scores[name] = scores.get(name, 0.0) + bonus
                    why[name] = "learned" if why.get(name) != "text" else "text+learned"
                shown, hit = info.get("shown", 0), info.get("hit", 0)
                if name in scores and shown >= 3:
                    scores[name] *= 0.75 + 0.5 * (hit + 1) / (shown + 2)

        if graph_beta > 0 and scores:
            g = self.graph
            top = sorted(scores.items(), key=lambda x: -x[1])[:seeds]
            for seed, s in top:
                for nb in g.get(seed, ()):
                    d = math.sqrt(max(1, len(g.get(seed, ()))) * max(1, len(g.get(nb, ()))))
                    add = graph_beta * s / d
                    if add > 0.05:
                        scores[nb] = scores.get(nb, 0.0) + add
                        why.setdefault(nb, f"linked from {seed}")

        if fuzzy and self.fuzzy is not None:
            self._fuse(query, scores, why, dense)

        _fold_families(self.lib, scores)
        hits = []
        for name, s in sorted(scores.items(), key=lambda x: -x[1]):
            n = self.lib.notes[name]
            if not include_hubs and n.is_hub:
                continue
            sec = None
            if name in best_sec and n.sections:
                sec = n.sections[best_sec[name]]
            hits.append(Hit(n, round(s, 2), sec, why.get(name, "")))
        return hits


    def _fuse(self, query: str, scores: dict, why: dict, dense: Vault | None) -> None:
        """Add the fuzzy (and dense) signals to `scores`. Any failure leaves the word search as it was."""
        try:
            fz = self.fuzzy.scores(query)  # may be empty: the dense signal can still carry a question with no word in common
            hubs = {n for n, note in self.lib.notes.items() if note.is_hub}
            dn: dict = {}
            if dense is not None:
                from . import dense as dense_mod
                cand = set(_top({n: s for n, s in scores.items() if n not in hubs}, CANDIDATES)) | set(_top(fz, CANDIDATES))
                dn = dense_mod.scores(dense, self.lib, query, cand)
            before = set(scores)
            fuse(scores, {n: s for n, s in fz.items() if n in self.lib.notes}, dn or None, hubs)
            for n in set(scores) - before:
                why.setdefault(n, "fuzzy")
        except Exception:  # noqa: BLE001 — fail open
            pass


def _fold_families(lib: Library, scores: dict) -> None:
    """One entry per family in `scores`: the best member keeps the family's place, the second best adds 0.2 of its
    score, the others leave. A vault without split notes is not changed."""
    fam: dict[str, list[str]] = {}
    for name in scores:
        n = lib.notes.get(name)
        if n is not None and (n.meta.get("part_of") or name in _parents(lib)):
            fam.setdefault(lib.family(name), []).append(name)
    for members in fam.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: -scores[m])
        scores[members[0]] += 0.2 * scores[members[1]]
        for m in members[1:]:
            del scores[m]


def _parents(lib: Library) -> set[str]:
    """Names of the notes that have parts (cached on the library: it is built once per vault state)."""
    got = getattr(lib, "_parents", None)
    if got is None:
        got = set()
        for n in lib.notes.values():
            up = n.meta.get("part_of")
            if up:
                r = lib.resolve(str(up).strip())
                if r is not None:
                    got.add(r.name)
        try:
            lib._parents = got  # type: ignore[attr-defined]
        except AttributeError:
            pass
    return got


def learned_model(v: Vault, max_age_s: int = 3600) -> dict:
    """What recall has learned from past reads. Rebuilt from the event log at most once an hour."""
    import time
    p = v.path("state", "learned.json")
    try:
        fresh = time.time() - p.stat().st_mtime < max_age_s
    except OSError:
        fresh = False
    cached = load_json(p, None) if fresh else None
    if cached is not None:
        return cached
    from .metrics import build_learned
    from .util import save_json
    model = build_learned(v)
    save_json(p, model)
    return model


def snippet(section: Section | None, query: str, max_lines: int = 3) -> str:
    if section is None:
        return ""
    q = set(terms(query))
    lines = [l.strip() for l in section.body.splitlines() if l.strip() and not l.startswith("## ")]
    ranked = sorted(lines, key=lambda l: -len(q & set(terms(l))))
    keep = [l for l in ranked[:max_lines] if q & set(terms(l))]
    keep.sort(key=lines.index)
    return "\n".join(keep)
