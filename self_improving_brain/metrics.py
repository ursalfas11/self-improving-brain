"""Measure whether the brain actually gets smarter — and tune itself from the numbers.

Key numbers:
  corrections/100    your corrections per 100 messages, per ISO week (should fall). Once the nightly judge has
                     looked at a moment and found it was no correction, it no longer counts.
  brain share        what the hooks put into your agent's context, as a share of the tokens your sessions used
  recall precision   share of injected notes the agent then opened
  relapse            a correction on a lesson's topic *after* the lesson existed
                       ignored = lesson was shown in that session and still broken  -> sharpen rule
                       missed  = lesson was not shown                                -> widen triggers
"""
from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict

from . import events
from .config import Vault
from .notes import Library
from .util import days_since, iso_week, load_json, save_json, terms


def _within(t0: str, t1: str, seconds: int) -> bool:
    """A read only teaches recall if it follows the prompt closely (same question)."""
    try:
        return 0 <= (dt.datetime.fromisoformat(t1) - dt.datetime.fromisoformat(t0)).total_seconds() <= seconds
    except ValueError:
        return False


def build_learned(v: Vault) -> dict:
    model: dict[str, dict] = defaultdict(lambda: {"shown": 0, "hit": 0, "terms": Counter()})
    last_terms: dict[str, list[str]] = {}
    recalled: dict[str, set] = defaultdict(set)
    hit_once: set = set()
    for e in events.all_events(v):
        s = e.get("session", "")
        if s == "doctor":  # `brain doctor` probes are not real questions
            continue
        k = e.get("k")
        if k == "recall":
            last_terms[s] = (str(e.get("t", "")), e.get("terms", [])[:8])
            for n in e.get("notes", []):
                model[n]["shown"] += 1
                recalled[s].add(n)
        elif k == "read":
            n = e.get("note")
            if not n:
                continue
            if n in recalled[s]:
                if (s, n) not in hit_once:
                    model[n]["hit"] += 1
                    hit_once.add((s, n))
            elif s in last_terms and _within(last_terms[s][0], str(e.get("t", "")), 900):
                for t in last_terms[s][1][:6]:
                    model[n]["terms"][t] += 1
    return {k: {"shown": m["shown"], "hit": m["hit"], "terms": dict(m["terms"].most_common(40))}
            for k, m in model.items()}


def recall_numbers(v: Vault, days: int = 30, since: str = "") -> dict:
    """Recall in use: prompts, injections, how many of them were read (hits), notes read that recall did not offer
    (finds). `since` (an ISO time) counts only what came after it: the window after a threshold step."""
    ev = [e for e in events.all_events(v)
          if (days_since(e.get("t", "")) or 0) <= days and e.get("session") != "doctor"
          and str(e.get("t", "")) >= since]
    prompts = [e for e in ev if e.get("k") == "recall" and e.get("via") != "search"]
    fam = _family_of(v)  # a part read after its note was offered is a hit: the parts are that note's text
    shown = [(e.get("session"), fam(n)) for e in prompts for n in e.get("notes", [])]
    shown_set = set(shown)
    reads = {(e.get("session"), fam(e.get("note"))) for e in ev if e.get("k") == "read"}
    hits = len(shown_set & reads)
    finds = len({r for r in reads if r not in shown_set})
    return {"prompts": len(prompts), "injections": len(shown_set), "hits": hits, "finds": finds,
            "precision": round(hits / len(shown_set), 2) if shown_set else None,
            "fire_rate": round(sum(1 for e in prompts if e.get("notes")) / len(prompts), 2) if prompts else None}


def _family_of(v: Vault):
    """name -> the name of its family (Library.family); the name itself when the vault cannot be read."""
    try:
        from . import cache
        lib = cache.library(v)
    except Exception:  # noqa: BLE001 — the numbers must not fail on a vault that is being edited
        return lambda name: name
    if not any(n.meta.get("part_of") for n in lib.notes.values()):
        return lambda name: name
    memo: dict = {}

    def fam(name):
        if not isinstance(name, str):
            return name
        if name not in memo:
            memo[name] = lib.family(name)
        return memo[name]
    return fam


def session_count(v: Vault) -> int:
    return len(_sessions(v))


def _sessions(v: Vault) -> dict[str, dict]:
    """The newest `turns` event per session (a session is re-read while it grows)."""
    last: dict[str, dict] = {}
    for e in events.all_events(v, "turns"):
        last[e.get("session", "")] = e
    return last


def weekly_curve(v: Vault, weeks: int = 8) -> list[dict]:
    from .learn import all_drafts
    noise = {d.get("id") for d in all_drafts(v) if d.get("status") == "noise"}
    false_alarms = Counter(e.get("session", "") for e in events.all_events(v, "correction") if e.get("draft") in noise)
    per = defaultdict(lambda: [0, 0])
    for s, e in _sessions(v).items():
        w = e.get("week", "?")
        per[w][0] += e.get("user", 0)
        per[w][1] += max(0, e.get("corrections", 0) - false_alarms[s])
    rows = [{"week": w, "messages": m, "corrections": c, "per100": round(100 * c / m, 1) if m else 0.0}
            for w, (m, c) in sorted(per.items())]
    return rows[-weeks:]


def efficiency(v: Vault, weeks: int = 4) -> dict:
    """What the brain costs your agent: injected tokens against the tokens your sessions used (last `weeks`)."""
    from . import adapters
    tal = events.tallies(v)
    used, codex = defaultdict(int), defaultdict(int)
    for e in _sessions(v).values():
        used[e.get("week", "?")] += int(e.get("tokens") or 0)
        codex[e.get("week", "?")] += e.get("source") == "codex"
    keys = sorted(set(tal) | set(used))[-weeks:]
    # Codex has no hooks: the block in ~/.codex/AGENTS.md sits in each of its sessions, so it counts there
    block = len(adapters.block(v)) if adapters.has_block(adapters.TARGETS["codex"]()) else 0
    injected = (sum(int(tal.get(w, {}).get("inject_chars", 0)) for w in keys) + block * sum(codex[w] for w in keys)) // 4
    calls = sum(int(tal.get(w, {}).get("inject_calls", 0)) for w in keys)
    total = sum(used[w] for w in keys)
    return {"weeks": len(keys), "injected": injected, "calls": calls, "session_tokens": total,
            "share": round(injected / total, 5) if total else None}


def installed(v: Vault) -> str:
    """The day the brain started working for you: the line between your history and what the brain changed.
    Kept once; for a vault from before 0.2, the first day a hook showed something."""
    p = v.path("state", "installed.json")
    day = str(load_json(p, {}).get("day") or "")
    if not day:
        first = next((e.get("t") for e in events.all_events(v) if e.get("k") in ("recall", "lesson", "read")), "")
        day = str(first or dt.date.today().isoformat())[:10]
        save_json(p, {"day": day})
    return day


def trend(curve: list[dict], min_messages: int = 30, installed: str = "") -> float | None:
    """Change of the last full week against the four weeks before it, in percent (negative = fewer mistakes).
    None until a full week with the brain is over: a change in your history is not the brain's."""
    rows = [r for r in curve if r["messages"] >= min_messages]
    this = iso_week(dt.date.today().isoformat())
    if rows and rows[-1]["week"] == this:
        rows = rows[:-1]  # the running week is not over yet
    if len(rows) < 2 or (installed and rows[-1]["week"] <= iso_week(installed)):
        return None
    last, before = rows[-1], rows[-5:-1]
    base = sum(r["corrections"] for r in before) / max(1, sum(r["messages"] for r in before)) * 100
    return round(100 * (last["per100"] - base) / base) if base else None


def week_digest(v: Vault) -> dict:
    """What the brain did in the last seven days, for the weekly line and `brain`."""
    from . import journal, llm
    first = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    js = journal.since(v, first)
    kinds = Counter(e.get("kind") for e in js)
    eff = efficiency(v)
    return {"rules": kinds["rule"], "sharpened": kinds["sharpen"] + kinds["mechanism"], "retired": kinds["retire"],
            "facts": kinds["fact"], "trend": trend(weekly_curve(v, 12), installed=installed(v)), "share": eff["share"],
            "cost": llm.spent_since(v, first)}


def since_start(curve: list[dict], min_messages: int = 30, installed: str = "") -> dict | None:
    """The last full week against the weeks before the brain (up to four), shown after two full weeks with it.
    Without history from before, the brain's own first two weeks are the baseline."""
    rows = [r for r in curve if r["messages"] >= min_messages]
    if rows and rows[-1]["week"] == iso_week(dt.date.today().isoformat()):
        rows = rows[:-1]
    start = iso_week(installed) if installed else ""
    before = [r for r in rows if r["week"] < start][-4:]
    if before:
        base = 100 * sum(r["corrections"] for r in before) / max(1, sum(r["messages"] for r in before))
        after = [r for r in rows if r["week"] > start]  # the week it came in is half yours, half the brain's
        out = {"now": None, "base": round(base, 1), "change": None, "since": installed[:10]}
        if len(after) >= 2 and base:
            out.update(now=after[-1]["per100"], change=round(100 * (after[-1]["per100"] - base) / base))
        return out
    rows = [r for r in rows if r["week"] >= start]
    if len(rows) < 3:
        return None
    base = 100 * sum(r["corrections"] for r in rows[:2]) / sum(r["messages"] for r in rows[:2])
    if not base:
        return None
    y, w = (int(x) for x in rows[0]["week"].split("-W"))
    return {"now": rows[-1]["per100"], "base": round(base, 1), "change": round(100 * (rows[-1]["per100"] - base) / base),
            "since": dt.date.fromisocalendar(y, w, 1).isoformat()}


def learned_text(d: dict) -> str:
    parts = [f"{d['rules']} new rule{'s' * (d['rules'] != 1)}" if d["rules"] else "",
             f"{d['sharpened']} sharpened" if d["sharpened"] else "",
             f"{d['facts']} fact{'s' * (d['facts'] != 1)} filed" if d["facts"] else "",
             f"{d['retired']} retired" if d["retired"] else ""]
    return " · ".join(x for x in parts if x) or "nothing new to learn"


def digest_line(d: dict) -> str:
    parts = [learned_text(d)]
    if d.get("trend") is not None:
        parts.append(f"mistakes {'−' if d['trend'] < 0 else '+'}{abs(d['trend'])} %")
    if d.get("share") is not None:
        parts.append(f"brain cost {100 * d['share']:.1f} % of your tokens")
    return "🧠 This week: " + " · ".join(parts) + " — `brain review` shows it, undo anything."


def lesson_health(v: Vault, lib: Library | None = None) -> list[dict]:
    lib = lib or Library(v.root)
    shown = Counter()
    last_shown: dict[str, str] = {}
    for e in events.all_events(v, "lesson"):
        shown[e.get("id")] += 1
        last_shown[e.get("id")] = e.get("t", "")
    corrections = events.all_events(v, "correction")
    violations = Counter(e.get("id") for e in events.all_events(v, "violation"))
    out = []
    for l in lib.lessons():
        topic = set(terms(l.rule + " " + " ".join(l.words)))
        ignored = missed = 0
        for c in corrections:
            when = (c.get("ts") or c.get("t") or "")[:10]
            if l.since and when <= l.since:
                continue  # the mistake that created the lesson is not a relapse
            overlap = len(topic & set(terms(c.get("text", ""))))
            if overlap < 2:
                continue
            if l.id in c.get("lessons_shown", []):
                ignored += 1
            else:
                missed += 1
        age = days_since(l.since) if l.since else None
        verdict = "ok"
        if violations[l.id] >= 2 and l.mechanism in ("reflex", "skill", "always"):
            verdict = f"broken {violations[l.id]}× despite the rule → brain promote {l.id} --to guard"
        elif ignored >= 2:
            verdict = "sharpen rule or use guard"
        elif missed >= 2:
            verdict = "widen triggers"
        elif l.mechanism != "always" and shown[l.id] == 0 and age is not None and age >= 30:
            verdict = "dormant: retrigger or drop"
        out.append({"id": l.id, "note": l.note, "mechanism": l.mechanism, "shown": shown[l.id],
                    "last": last_shown.get(l.id, "")[:10], "ignored": ignored, "missed": missed,
                    "violations": violations[l.id], "check": bool(l.check),
                    "verdict": verdict})
    return out


TUNE_UP, TUNE_DOWN = 1.15, 0.9   # one step: at most 15 % up or 10 % down ...
TUNE_STEP_MAX = 1.5               # ... and never more than this many points in one night
TUNE_BOUNDS = (2.0, 20.0)         # the night never sets it outside these
TUNE_MIN = 30                     # injections before the threshold is judged at all
TUNE_WATCH = 30                   # injections after a step before that step is judged
TUNE_MISS_W = 0.25                # an injection nobody read costs a quarter of what a read one is worth
TUNE_MARGIN = 0.02                # worth per prompt that may be lost to noise before a step counts as worse
TUNE_REST_DAYS = 7                # after a step was taken back: no step the same way for this long
TUNE_STATE = "autotune.json"


def worth(r: dict) -> float | None:
    """What recall is worth per prompt: a read injection counts 1, one nobody read costs TUNE_MISS_W. Per prompt,
    not per injection: a higher threshold always raises the precision, but it is only worth it while it does not
    cost more read notes than it saves unread ones."""
    if not r.get("prompts"):
        return None
    return round((r["hits"] - TUNE_MISS_W * (r["injections"] - r["hits"])) / r["prompts"], 3)


def _resting(st: dict, way: str) -> bool:
    rest = st.get("rest") if isinstance(st.get("rest"), dict) else {}
    return rest.get("way") == way and str(rest.get("until", "")) > dt.date.today().isoformat()


def autotune(v: Vault) -> str | None:
    """Raise the recall threshold when injections are mostly ignored, lower it when they land, within guard rails:
    TUNE_BOUNDS, at most TUNE_STEP_MAX points a night, one step at a time. Every step is a journal line (`brain
    undo` takes it back and the night does not step that way for TUNE_REST_DAYS). A step is judged once
    TUNE_WATCH injections came after it: if recall is worth less per prompt than before, the night takes it back
    itself and rests in that direction."""
    from . import journal
    p = v.path("state", TUNE_STATE)
    st = load_json(p, {})
    st = st if isinstance(st, dict) else {}
    th = float(v.get("recall_threshold"))
    last = st.get("last") if isinstance(st.get("last"), dict) else None
    if last and not last.get("judged") and float(last.get("to", -1)) == th:
        after = recall_numbers(v, since=str(last.get("t", "")))
        if after["injections"] < TUNE_WATCH:
            return None  # still watching the last step: no new one on top of it
        now, was = worth(after), last.get("worth")
        if now is not None and was is not None and now < float(was) - TUNE_MARGIN:
            back = float(last["from"])
            v.set("recall_threshold", back)
            e = journal.log(v, "tune", before=th, after=back, auto=True, way="up" if back > th else "down",
                            why=f"the step to {th} made recall worth less per prompt ({was} → {now} over "
                                f"{after['injections']} injections): taken back")
            last["judged"] = "taken back"
            st["rest"] = {"way": "up" if th > back else "down",
                          "until": (dt.date.today() + dt.timedelta(days=TUNE_REST_DAYS)).isoformat(), "by": e["id"]}
            save_json(p, st)
            return f"recall threshold {th} -> {back} (taken back: worth per prompt {was} → {now})"
        last["judged"] = "kept"
        save_json(p, st)
    r = recall_numbers(v)
    if r["injections"] < TUNE_MIN or r["precision"] is None:
        return None
    new = th
    if r["precision"] < 0.35:
        new = min(th * TUNE_UP, th + TUNE_STEP_MAX)
    elif r["precision"] > 0.7 and (r["fire_rate"] or 0) < 0.3:
        new = max(th * TUNE_DOWN, th - TUNE_STEP_MAX)
    new = round(min(TUNE_BOUNDS[1], max(TUNE_BOUNDS[0], new)), 2)
    way = "up" if new > th else "down"
    if new == th or _resting(st, way):
        return None
    v.set("recall_threshold", new)
    e = journal.log(v, "tune", before=th, after=new, way=way,
                    why=f"precision {r['precision']:.0%} over {r['injections']} injections")
    st["last"] = {"t": e["t"], "from": th, "to": new, "worth": worth(r), "id": e["id"]}
    save_json(p, st)
    return f"recall threshold {th} -> {new} (precision {r['precision']:.0%} over {r['injections']} injections)"


def undo_tune(v: Vault, e: dict) -> str:
    """`brain undo` of a threshold step (called by journal.undo): the old value, and no step that way for a while."""
    cur = float(v.get("recall_threshold"))
    if cur != float(e.get("after", -1)):
        raise ValueError(f"the recall threshold is {cur} now, not {e.get('after')} — set it with `brain config`")
    v.set("recall_threshold", float(e["before"]))
    p = v.path("state", TUNE_STATE)
    st = load_json(p, {})
    st = st if isinstance(st, dict) else {}
    way = e.get("way") or ("up" if float(e["after"]) > float(e["before"]) else "down")
    st["rest"] = {"way": way, "until": (dt.date.today() + dt.timedelta(days=TUNE_REST_DAYS)).isoformat(),
                  "by": e.get("id")}
    if isinstance(st.get("last"), dict) and st["last"].get("id") == e.get("id"):
        st["last"]["judged"] = "undone"
    save_json(p, st)
    return f"recall threshold {e['before']} again; the night does not step {way} for {TUNE_REST_DAYS} days"


def refresh_cache(v: Vault) -> None:
    save_json(v.path("state", "learned.json"), build_learned(v))
