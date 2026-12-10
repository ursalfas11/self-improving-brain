"""What the brain changed on its own, and how to take it back.

Every change the nightly run makes without asking is one line in `.brain/journal/<host>.jsonl`, with what it
needs to be undone (append-only and one file per machine, so syncing the vault never conflicts):

  rule       a new lesson                          undo: retired, and the topic is never learned again
  sharpen    a lesson's rule rewritten              undo: the old wording comes back
  mechanism  reflex -> always/guard, or back        undo: the old mechanism comes back
  retire     a lesson that never fired, or one too  undo: active again
             many
  fact       knowledge written into a note          undo: the added text leaves the note again
  drop       a claim that could not be filed        undo: it is in the inbox again
  replace    your newer word replaced a rule        undo: the old rule holds again
  care       upkeep fixed in a note or a rule       undo: as it was, and it is not fixed again
  merge      two notes that said the same           undo: both notes as they were
  join       two rules that demanded the same,      undo: both rules as they were, never joined again
             the older one carries both
  release    a rule an agent wrote, backed by your  undo: taken back like one without evidence
             own words in that session
  discard    a rule an agent wrote without that:    undo: it stands in the note again and counts
             removed, or set back to what counted
  guard      a rule that kept coming back despite   undo: the callout as it was; the night does not
             being shown became a guard, after a    promote it again
             replay against your real sessions
  unguard    that guard asked in vain (you let it   undo: the guard again
             through) and went back to its form
  tune       the recall threshold moved one step,   undo: the old value, and no step that way for a
             or a step that made recall worth less  week (metrics.autotune)
             was taken back

`brain review` lists the last two weeks, `brain undo <n>` takes one back. You have a veto, not a duty.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .config import Vault
from .util import append_jsonl, digest, host, now_iso, read_jsonl, short, today


def path(v: Vault) -> Path:
    return v.path("journal", f"{host()}.jsonl")


def log(v: Vault, kind: str, **data) -> dict:
    e = {"id": "j-" + digest(kind, now_iso(), str(sorted(data.items())))[:8], "t": now_iso(), "kind": kind, **data}
    append_jsonl(path(v), e)
    e["status"] = "done"
    return e


def entries(v: Vault) -> list[dict]:
    """Every change from every machine, oldest first, with status done or undone."""
    rows, undone = [], {}
    d = v.path("journal")
    for f in sorted(d.glob("*.jsonl")) if d.exists() else []:
        for e in read_jsonl(f):
            if e.get("kind") == "undo":
                undone[e.get("target")] = e
            else:
                rows.append(e)
    for e in rows:
        e["status"] = "undone" if e.get("id") in undone else "done"
        if e["status"] == "undone":
            e["undone"] = undone[e["id"]].get("t")
            e["undone_auto"] = bool(undone[e["id"]].get("auto"))  # the night took it back itself (a pause, not a veto)
    return sorted(rows, key=lambda e: str(e.get("t", "")))


def recent(v: Vault, days: int = 14, undone: bool = False) -> list[dict]:
    """Changes from the last `days` days, newest first: the ones still in force, and with `undone` the ones you took
    back too. That full list is what `brain undo <n>` counts, so the numbers do not shift after an undo."""
    from .util import days_since
    out = [e for e in entries(v) if (undone or e.get("status") == "done")
           and (days_since(str(e.get("t", ""))[:10]) or 0) <= days]
    return out[::-1]  # entries() keeps the written order within one second, so the last change is number 1


def count(v: Vault, lesson_id: str, kinds: tuple[str, ...]) -> int:
    return sum(1 for e in entries(v) if e.get("lesson") == lesson_id and e.get("kind") in kinds and e.get("status") == "done")


def since(v: Vault, first_day: str) -> list[dict]:
    return [e for e in entries(v) if e.get("status") == "done" and str(e.get("t", ""))[:10] >= first_day]


def describe(e: dict) -> tuple[str, str, str]:
    """(what, text, why) for one journal entry."""
    k = e.get("kind")
    if k == "rule":
        return "new rule", e.get("rule", ""), e.get("why", "")
    if k == "sharpen":
        return "sharper", e.get("after", ""), f"was: {short(e.get('before', ''), 90)}"
    if k == "mechanism":
        return f"{e.get('before')} → {e.get('after')}", e.get("rule", ""), e.get("why", "")
    if k == "retire":
        return "retired", e.get("rule", ""), e.get("why", "")
    if k == "fact":
        verb = {"new": "new note", "update": "updated", "append": "fact"}.get(e.get("action"), "fact")
        return verb, f"{e.get('note', '')} › {e.get('claim', '')}", e.get("why", "")
    if k == "drop":
        return "dropped", e.get("claim", ""), e.get("why", "")
    if k == "replace":
        return "replaced", e.get("rule", ""), f"was {e.get('replaced')}: {short(e.get('before', ''), 90)}"
    if k == "care":
        return "tidied", f"{e.get('lesson') or e.get('note', '')} › {e.get('what', '')}", e.get("why", "")
    if k == "merge":
        return "merged", f"{e.get('other', '')} into {e.get('note', '')}", e.get("why", "")
    if k == "join":
        return "joined", f"{e.get('joined', '')} into {e.get('lesson', '')}: {e.get('rule', '')}", e.get("why", "")
    if k == "release":
        if e.get("how") == "narrowing":
            return "narrowed", e.get("rule", ""), f"an agent wrote it; {short(e.get('quote', ''), 110)}"
        return "confirmed", e.get("rule", ""), f"an agent wrote it; you said: “{short(e.get('quote', ''), 80)}”"
    if k == "guard":
        return "guard", f"{e.get('lesson', '')} › {e.get('rule', '')}", e.get("why", "")
    if k == "unguard":
        return "guard lifted", f"{e.get('lesson', '')} › {e.get('rule', '')}", e.get("why", "")
    if k == "discard":
        return "taken back", e.get("rule", ""), f"an agent wrote it; {e.get('why', '')}"
    if k == "tune":
        return ("threshold taken back" if e.get("auto") else "threshold"), \
            f"recall threshold {e.get('before')} → {e.get('after')}", e.get("why", "")
    return k or "?", "", ""


def sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def find(v: Vault, ref: str) -> dict | None:
    """An entry by id (j-…) or by its number in `brain review`."""
    ref = ref.strip()
    if ref.isdigit():  # newest first, so a longer window only adds rows at the end: the numbers stay the same
        rows = recent(v, days=366, undone=True)
        return rows[int(ref) - 1] if 0 < int(ref) <= len(rows) else None
    return next((e for e in entries(v) if e.get("id") == ref), None)


def undo(v: Vault, ref: str) -> str:
    """Take one change back. Returns what happened, raises ValueError when it cannot be done safely."""
    from . import learn
    from .notes import Library, atomic_write
    from .util import terms
    e = find(v, ref)
    if e is None:
        raise ValueError(f"nothing to undo for {ref!r} — `brain review` lists what can be undone")
    if e.get("status") != "done":
        what, text, _ = describe(e)
        raise ValueError(f"{what} “{short(text, 60)}” was already undone")
    kind, lid = e.get("kind"), e.get("lesson", "")
    if kind == "rule":
        lesson = next((l for l in Library(v.root).lessons(retired=True) if l.id == lid), None)
        if lesson is not None and not lesson.retired:
            learn.set_lesson_field(v, lid, "retired", f"{today()} · undone by you", by="undo")
        words = (lesson.words if lesson and len(lesson.words) >= 2
                 else [w for w in terms(e.get("rule", "")) if w not in learn.FILLER][:4])
        learn.block(v, words, f"undone: {short(e.get('rule', ''), 120)}")
        msg = f"rule {lid} retired; this topic is not learned again"
    elif kind == "sharpen":
        learn.set_lesson_field(v, lid, "rule", e["before"], by="undo")
        msg = f"{lid} has its old wording again"
    elif kind == "mechanism":
        learn.set_lesson_field(v, lid, "mechanism", e["before"], by="undo")
        msg = f"{lid} is {e['before']} again"
    elif kind == "retire":
        learn.set_lesson_field(v, lid, "retired", "", by="undo")
        msg = f"{lid} is active again"
    elif kind == "fact":
        p = _inside(v, e["path"])
        cur = p.read_text(encoding="utf-8") if p.exists() else None
        if e.get("action") == "new":
            if cur is None:
                msg = f"{e['path']} is already gone"
            elif sha(cur) != e.get("after"):
                raise ValueError(f"{e['path']} changed since the brain wrote it — edit it by hand")
            else:
                p.unlink()
                msg = f"removed the note the brain wrote, {e['path']}"
            hub = e.get("hub")
            if hub and _inside(v, hub).exists():
                h = (v.root / hub).read_text(encoding="utf-8")
                if e.get("hub_line") and e["hub_line"] in h:
                    atomic_write(v.root / hub, _drop_block(h, e["hub_line"]))
        else:
            added, old = e.get("text", ""), e.get("old")
            if cur is None or not added or cur.count(added) != 1:
                raise ValueError(f"{e['path']} changed since the brain wrote it — edit it by hand")
            if e.get("action") == "update" and old is not None:
                atomic_write(p, cur.replace(added, old, 1))
                msg = f"{e.get('note') or e['path']} says again: “{short(old, 80)}”"
            else:
                atomic_write(p, _drop_block(cur, added))
                msg = f"took “{short(added, 80)}” out of {e.get('note') or e['path']}"
    elif kind == "drop":
        from . import inbox
        inbox.reopen(v, {"id": e.get("item", ""), "type": e.get("type", "fact"), "claim": e.get("claim", ""),
                         "quote": e.get("quote", ""), "source": e.get("source", "")})
        msg = f"“{short(e.get('claim', ''), 80)}” is in the inbox again"
    elif kind == "replace":
        new = next((l for l in Library(v.root).lessons(retired=True) if l.id == lid), None)
        if new is not None and not new.retired:
            learn.set_lesson_field(v, lid, "retired", f"{today()} · undone by you", by="undo")
        learn.set_lesson_field(v, e["replaced"], "retired", "", by="undo")
        words = (new.words if new and len(new.words) >= 2
                 else [w for w in terms(e.get("rule", "")) if w not in learn.FILLER][:4])
        learn.block(v, words, f"undone: {short(e.get('rule', ''), 120)}")
        msg = f"{e['replaced']} holds again; {lid} is retired and the topic is not learned again"
    elif kind in ("care", "merge"):
        from . import care
        msg = care.undo(v, e)
    elif kind == "join":
        from . import themes
        msg = themes.undo_join(v, e)
    elif kind == "release":  # the evidence does not hold after all: the lesson goes the way of one without
        from . import trust
        lesson = next((l for l in Library(v.root).lessons(retired=True) if l.id == lid), None)
        if lesson is None or trust.discard(v, lesson, {"before": e.get("before", ""), "counted": e.get("counted")}, "undone by you",
                                           undo_of=e["id"]) is None:
            raise ValueError(f"{lid} is no longer in its note")
        if e.get("how") != "narrowing":  # a narrowing says nothing against the topic itself
            learn.block(v, lesson.words if len(lesson.words) >= 2
                        else [w for w in terms(e.get("rule", "")) if w not in learn.FILLER][:4],
                        f"undone: {short(e.get('rule', ''), 120)}")
        msg = (f"{lid} is back to what counted before" if e.get("before")
               else f"{lid} left its note; this topic is not learned again")
    elif kind in ("guard", "unguard"):
        from . import autoguard
        msg = autoguard.undo(v, e)
    elif kind == "tune":
        from . import metrics
        msg = metrics.undo_tune(v, e)
    elif kind == "discard":  # you want the lesson after all: the callout that was taken back returns
        from . import trust
        p = v.root / str(e.get("path") or "")
        if not p.exists():
            raise ValueError(f"{e.get('path')} is gone — add the rule with `brain lesson`")
        cur, block = p.read_text(encoding="utf-8"), str(e.get("block") or "")
        span = trust._block(cur, lid)
        if span is not None and not e.get("before"):
            raise ValueError(f"{lid} already stands in {e.get('path')} again")
        if span is not None:
            lines = cur.split("\n")
            atomic_write(p, "\n".join(lines[:span[0]] + block.split("\n") + lines[span[1]:]))
        else:
            atomic_write(p, cur.rstrip() + "\n\n" + block + "\n")
        lesson = next((l for l in Library(v.root).lessons(retired=True) if l.id == lid), None)
        # your own terminal vouches for it. Run by an agent it needs your word: name this entry's id in the session
        trust.hold(trust.in_agent_session())
        try:
            if lesson is not None:
                trust.record(v, [lesson], "undo")
        finally:
            trust.hold(False)
        msg = f"{lid} stands in {e.get('path')} again"
    else:
        raise ValueError(f"{e['id']} ({kind}) cannot be undone")
    append_jsonl(path(v), {"id": "j-" + digest("undo", e["id"], now_iso())[:8], "t": now_iso(), "kind": "undo",
                           "target": e["id"]})
    if kind == "discard":
        msg += f" ({e['id']})"  # an agent that ran this for you: your message naming this id is the evidence
    return msg


def _inside(v: Vault, rel: str) -> Path:
    """A path from a journal entry. Journals arrive from every machine through git: an entry that points
    outside the vault (absolute, ..) is never followed, whatever its checksum says."""
    root = v.root.resolve()
    p = (root / rel).resolve()
    if not p.is_relative_to(root) or p == root or ".git" in p.relative_to(root).parts:
        raise ValueError(f"{rel} is not a note in this vault")
    return p


def _drop_block(text: str, block: str) -> str:
    """Remove an appended block and the blank line the append put before it. Only while it still stands as whole
    lines: a sentence you added to its line would otherwise end up glued to the line before."""
    i = text.find(block)
    end = i + len(block)
    if i < 0 or (i and text[i - 1] != "\n") or (end < len(text) and text[end] != "\n"):
        raise ValueError("the note changed around what the brain added — edit it by hand")
    for cand in ("\n\n" + block, "\n" + block, block):
        if cand in text:
            return text.replace(cand, "", 1)
    return text
