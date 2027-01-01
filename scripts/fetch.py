#!/usr/bin/env python3
"""Refresh site/data/ledger.json for the Congress Bill Ledger.

Sources
  - Congress.gov API v3 (bills, actions, cosponsors, House roll calls beta)
  - Voteview Senate roll calls (CSV); senate.gov refuses automated clients
  - data/curated.json (hand-curated layer; always wins over fetched fields)

The API key is read from the CONGRESS_API_KEY environment variable only.
It is never written to disk or printed.

Modes (MODE env var)
  auto   decide from the clock and the session calendar (used by the schedule)
  full   refresh bills and votes now
  votes  refresh votes only
  backfill      queue every qualifying bill of the current Congress (since
                BACKFILL_SINCE, default the Congress's first day); later runs
                work through the queue in batches
  backfill-dry  count what a backfill would queue; writes nothing
  offline  no network; rebuild from curated + last ledger (for testing)

Standard library only, so the workflow needs no installs.
"""
from __future__ import annotations

import datetime as dt
import csv
import html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CURATED = ROOT / "data" / "curated.json"
VEHICLES = ROOT / "data" / "vehicles.json"     # hand-edited vehicle swaps; nothing writes it
SUMMARIES = ROOT / "data" / "summaries.json"   # CRS summaries, kept between runs
COSPONSORS = ROOT / "site" / "data" / "cosponsors.json"  # cosponsor names per bill, loaded only when a reader asks
ROLLCALLS = ROOT / "site" / "data" / "rollcalls.json"  # written by rollcalls.py
ARCHIVE = ROOT / "site" / "data" / "archive"  # past Congresses
TRACKED = ROOT / "data" / "tracked.json"          # bills found by discovery
OUT = ROOT / "site" / "data" / "ledger.json"

API = "https://api.congress.gov/v3"
BACKFILL_BATCH = 100   # bills fetched per hourly run while a backfill queue exists
STALE_PER_RUN = 25     # safety-net re-downloads of bills untouched for a week
UA = "congress-ledger/1.0 (+https://github.com/narmendariz1984/congress-ledger)"
CT = dt.timezone(dt.timedelta(hours=-6))          # display only; logic uses UTC dates

WARN: list[str] = []


def warn(msg: str) -> None:
    WARN.append(msg)
    print(f"warning: {msg}", file=sys.stderr)


# ---------------------------------------------------------------- http

def _get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504):
                ra = e.headers.get("Retry-After", "") if e.headers else ""
                wait = int(ra) if ra.isdigit() else 2 * (attempt + 1)
                time.sleep(min(wait, 60))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise last  # type: ignore[misc]


def api(path: str, **params) -> dict:
    key = os.environ.get("CONGRESS_API_KEY", "").strip()
    if not key:
        raise RuntimeError("CONGRESS_API_KEY is not set")
    params = {"format": "json", **params, "api_key": key}
    url = f"{API}/{path.lstrip('/')}?{urllib.parse.urlencode(params)}"
    try:
        return json.loads(_get(url))
    except urllib.error.HTTPError as e:
        # never echo the URL: it carries the key
        raise RuntimeError(f"Congress.gov API {e.code} on /{path.split('?')[0]}") from None


def api_all(path: str, list_key: str, limit: int = 250, cap: int = 2000, **params) -> list:
    out, offset = [], 0
    while offset < cap:
        page = api(path, limit=limit, offset=offset, **params)
        items = page.get(list_key) or []
        out.extend(items)
        if not (page.get("pagination") or {}).get("next") or not items:
            break
        offset += limit
    return out


# ---------------------------------------------------------------- helpers

TYPE_SLUG = {
    "hr": "house-bill", "s": "senate-bill",
    "hjres": "house-joint-resolution", "sjres": "senate-joint-resolution",
    "hres": "house-resolution", "sres": "senate-resolution",
    "hconres": "house-concurrent-resolution", "sconres": "senate-concurrent-resolution",
}
TYPE_LABEL = {
    "hr": "H.R.", "s": "S.", "hjres": "H.J.Res.", "sjres": "S.J.Res.",
    "hres": "H.Res.", "sres": "S.Res.", "hconres": "H.Con.Res.", "sconres": "S.Con.Res.",
}
AREA_MAP = {
    "Health": "Health care",
    "Taxation": "Taxation",
    "Housing and Community Development": "Housing",
    "Economics and Public Finance": "Budget & appropriations",
    "Civil Rights and Liberties, Minority Issues": "Civil rights",
    "Immigration": "Immigration",
    "Labor and Employment": "Labor & wages",
    "Energy": "Climate & energy",
    "Environmental Protection": "Climate & energy",
    "Crime and Law Enforcement": "Courts & justice",
    "Law": "Courts & justice",
    "Families": "Child care",
    "Social Welfare": "Child care",
    "Government Operations and Politics": "Accountability & oversight",
}


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def congress_url(congress: int, btype: str, number: int) -> str:
    return f"https://www.congress.gov/bill/{ordinal(congress)}-congress/{TYPE_SLUG.get(btype, btype)}/{number}"


def current_congress(today: dt.date) -> tuple[int, int]:
    """(congress, session) for a date. Congress n starts Jan 3 of year 1789 + 2(n-1)."""
    y = today.year
    if today < dt.date(y, 1, 3):
        y -= 1
    congress = (y - 1789) // 2 + 1
    session = 1 if (y - 1789) % 2 == 0 else 2
    return congress, session


def congress_now(now: dt.datetime) -> tuple[int, int]:
    """(congress, session) at a moment: a new one starts Jan 3 at noon Eastern, not midnight."""
    return current_congress((now.astimezone(dt.timezone.utc) - dt.timedelta(hours=17)).date())


def first_day_of(congress: int) -> str:
    return f"{1789 + 2 * (congress - 1)}-01-03"


def bill_id(congress: int, btype: str, number: int) -> str:
    return f"{congress}-{btype.lower()}{int(number)}"


# ---------------------------------------------------------------- stage logic

STAGE_RULES = [
    (6, re.compile(r"became public law|signed by president", re.I)),
    (5, re.compile(r"presented to president", re.I)),
]
# Congress.gov has two wordings for a passage: "Passed/agreed to in House: ..." and, since
# mid-December 2026, "Passed House: ...". Both are read everywhere below.
PASSED_H = re.compile(r"passed/agreed to in house|(?:^|\n)\s*passed house\b|on passage passed|on motion to suspend the rules and pass the bill.*agreed", re.I)
PASSED_S = re.compile(r"passed/agreed to in senate|passed senate", re.I)
FLOOR = re.compile(r"cloture|motion to proceed|considered under|considered by senate|rule h\. ?res|discharge|failed of passage|on passage", re.I)
COMMITTEE = re.compile(r"reported|ordered to be reported|markup|committee consideration|placed on (the )?(union|house|senate legislative) calendar", re.I)
VETO = re.compile(r"vetoed by president", re.I)
# A decisive floor vote that failed. Not counted: motions to recommit, commit or
# instruct conferees, amendments, and motions to reconsider (routine, or a retry).
KILL = re.compile(
    r"cloture\b.{0,120}\bnot invoked|failed of passage|"
    r"motion to proceed\b.{0,120}\b(rejected|not agreed to)|"
    r"motion to discharge\b.{0,80}\brejected|table motion to discharge agreed to|motion to table the motion to discharge\b.{0,40}agreed to|"
    r"(on passage|suspend the rules and (pass|agree|concur)|that the (house|senate) (agree|concur))\b.{0,80}\bfailed\b|"
    r"rule h\. ?res\.? \d+ failed", re.I)
NOT_KILL = re.compile(r"^\s*motion (by senator \w+ )?to reconsider|the motion to reconsider|motion to (re)?commit|instruct conferees|amendment", re.I)
# Anything that moves a bill forward after a failed vote revives it, including the
# Senate bringing it back up: a new motion to proceed or a new cloture filing.
ADVANCE = re.compile(
    PASSED_H.pattern + "|" + PASSED_S.pattern +
    r"|cloture\b.{0,120}\binvoked(?<!not invoked)|motion to proceed\b.{0,120}\bagreed to|"
    r"presented to president|became public law|signed by president|motion to discharge\b.{0,80}\bagreed to|"
    r"motion to proceed to consideration of (the )?measure made|cloture motion\b.{0,80}\b(presented|filed)", re.I)


def killed(actions: list[dict]) -> bool:
    """True when the bill's most recent decisive floor vote failed and nothing
    moved it forward afterwards. Congress.gov lists actions newest first."""
    for a in actions:
        t = a.get("text") or ""
        # failing to accept the other chamber's changes is a failed final vote, not a failed amendment
        t = re.sub(r"\b(agree to|concur in) the (house|senate) amendments?\b", r"\1 the \2 version", t, flags=re.I)
        if NOT_KILL.search(t):
            continue
        if re.search(r"not invoked", t, re.I) and not KILL.search(t):
            continue
        if KILL.search(t):
            return True
        if ADVANCE.search(t):
            return False
    return False
# Keep rule (Nov 2026): laws, bills sent to or vetoed by the President, bills passed by
# both chambers, and bills that died or were fought over on the floor are always kept.
# A bill that passed only one chamber is kept only if that passage was a recorded vote,
# which drops the hundreds of voice-vote / unanimous-consent bills that never move again.
KEEP_RULE = "recorded-vote-v3"  # v3: any recorded rejection counts (e.g. motion to proceed rejected 48-51)
STATUS_RULE = "killed-v2"  # v2: a new motion to proceed or cloture filing after a failed vote means still in play
RULE_ONLY_WIDENS = True  # v2 -> v3 keeps strictly more bills: re-check dropped ones, not all
ALWAYS_KEEP = re.compile(r"became public law|signed by president|presented to president|vetoed|"
                         r"cloture|not invoked|motion to discharge|discharge petition|failed of passage|failed by|"
                         r"(rejected|not agreed to)[^.]{0,60}\b(yea-nay|yeas and nays|record vote|roll no)", re.I)
PASSAGE = re.compile(r"\bpass(ed)?\b|on passage|agreed to", re.I)
RECORDED = re.compile(r"record vote|roll no\.|yeas and nays|yea-nay|\b\d{1,3}\s*-\s*\d{1,3}\b", re.I)
VOICE = re.compile(r"voice vote|unanimous consent|without objection", re.I)


def recorded_passage(actions: list[dict]) -> bool:
    for a in actions:
        t = a.get("text") or ""
        if not PASSAGE.search(t) or VOICE.search(t):
            continue
        if a.get("recordedVotes") or RECORDED.search(t):
            return True
    return False
# Auto-tracking bar: a recorded floor event, not just committee work
MATURE_HINT = re.compile(r"passed|agreed to|on passage|cloture|discharge|presented to president|became public law|vetoed|failed of passage|not invoked", re.I)
# Looser net for discovery: fetch_bill() still has to find a STRONG action before a bill is kept.
CANDIDATE = re.compile(MATURE_HINT.pattern + r"|received in the|held at the desk|veto|failed|signed by", re.I)
STRONG = re.compile(r"passed/agreed to in (house|senate)|passed senate|on passage|cloture|motion to discharge|discharge petition|presented to president|became public law|vetoed|failed of passage", re.I)


def derive(actions: list[dict], laws: list) -> dict:
    texts = [(a.get("actionDate") or "", a.get("text") or "") for a in actions]
    all_text = " \n".join(t for _, t in texts)
    stage = 0
    if COMMITTEE.search(all_text):
        stage = max(stage, 1)
    if FLOOR.search(all_text):
        stage = max(stage, 2)
    ph, ps = bool(PASSED_H.search(all_text)), bool(PASSED_S.search(all_text))
    if ph or ps:
        stage = max(stage, 3)
    if ph and ps:
        stage = max(stage, 4)
    for s, rx in STAGE_RULES:
        if rx.search(all_text):
            stage = max(stage, s)
    if laws:
        stage = 6
    if stage == 6:
        status = "law"
    elif VETO.search(all_text):
        status = "vetoed"
    elif killed(actions):
        status = "killed"
    elif stage >= 4:
        status = "passed2"  # both chambers; stage 5 means it's with the President
    elif stage >= 3:
        status = "passed1"
    else:
        status = "moving"
    strong = bool(laws) or bool(ALWAYS_KEEP.search(all_text)) or (ph and ps) or ((ph or ps) and recorded_passage(actions))
    return {"reached": stage, "status": status, "strong": strong, "recorded": recorded_passage(actions)}


# --- who signed or vetoed, and how each chamber passed it -------------------------------
# Inauguration days: the outgoing president serves until noon, the incoming one after. A
# signing date alone can't tell them apart, and it has gone both ways (the incoming president
# signed Public Law 115-2 on Jan 20, 2017). The rule here counts an inauguration day as the
# outgoing president's ("Biden through Jan 20, 2025, Trump after"); a curated outcome.pres
# overrides it for any bill where that's wrong.
PRESIDENTS = [  # (first full day in office, name, party)
    ("1993-01-21", "Bill Clinton", "D"), ("2001-01-21", "George W. Bush", "R"),
    ("2009-01-21", "Barack Obama", "D"), ("2017-01-21", "Donald Trump", "R"),
    ("2021-01-21", "Joe Biden", "D"), ("2025-01-21", "Donald Trump", "R"),
]
PASS_RULE = "passed-v2"  # v2: reads "Passed House: ..." too; "passed both chambers" status; signing details before the law number
OUTCOME_RULE = "outcome-v2"  # v2: veto message as "House Document (119-119)", override tally from either action  # v1: president, signing date, veto, how each chamber passed it

SIGNED = re.compile(r"^\s*signed by president", re.I)
BECAME = re.compile(r"became public law", re.I)
OVERRIDE_WON = re.compile(r"passed (house|senate) over veto|over (the )?(president's )?veto.*\b(passed|agreed to)\b|became public law.*over veto", re.I)
HDOC = re.compile(r"\b(?:H\.\s*Doc\.?|House Document)\s*(?:No\.?\s*)?\(?(\d{2,3})\s*[-\u2013]\s*(\d{1,4})\)?", re.I)  # "H. Doc. 119-119" or "printed as a House Document (119-119)"
PASS_ACT = re.compile(
    r"passed/agreed to in (house|senate)|^\s*passed (house|senate)\b|"
    r"resolving differences -- (house|senate) actions:.*\b(agree|agreed|concur|concurred)\b|"
    r"(house|senate) agreed to (the )?(senate|house) amendment|"
    r"(house|senate) agreed to (the )?conference report|conference report agreed to", re.I)
NOT_PASS = re.compile(r"\bfail|not agreed|rejected|motion to reconsider|motion to table|recommit|amendment to the (house|senate) amendment", re.I)
ROLL_H = re.compile(r"roll no\.\s*(\d+)", re.I)
ROLL_S = re.compile(r"record vote (?:number|no\.?):?\s*(\d+)", re.I)


def president_on(day: str | None) -> tuple[str, str] | None:
    """(name, party) of the president who could sign on `day` (YYYY-MM-DD); see the note above."""
    if not day:
        return None
    found = None
    for start, name, party in PRESIDENTS:
        if day[:10] >= start:
            found = (name, party)
    return found


def passages(actions: list[dict]) -> dict:
    """Each chamber's final passing action: date, how (roll, voice, uc), tally and roll number."""
    out: dict[str, dict] = {}
    for a in sorted(actions, key=lambda a: a.get("actionDate") or ""):  # stable: same-day order kept
        text = (a.get("text") or "").strip()
        if not PASS_ACT.search(text) or NOT_PASS.search(text):
            continue
        m = re.search(r"^\s*passed (house|senate)\b|in (house|senate)|-- (house|senate) actions|(house|senate) agreed", text, re.I)
        word = next((g for g in (m.groups() if m else ()) if g), "")
        ch = "H" if word.lower() == "house" else "S" if word.lower() == "senate" else chamber_of(text, a)
        if ch not in ("H", "S"):
            continue
        rec = {"d": a.get("actionDate")}
        roll = (ROLL_H if ch == "H" else ROLL_S).search(text)
        t = TALLY.search(text)
        if roll and t:
            rec.update(how="roll", v=f"{t.group(1)}–{t.group(2)}", roll=int(roll.group(1)))
        elif re.search(r"voice vote", text, re.I):
            rec["how"] = "voice"
        elif re.search(r"unanimous consent|without objection", text, re.I):
            rec["how"] = "uc"
        elif t:
            rec.update(how="roll", v=f"{t.group(1)}–{t.group(2)}")
        else:
            rec["how"] = ""
        prev = out.get(ch)
        # the same vote is often listed twice on one day; keep the one with a roll number
        if prev and prev["d"] == rec["d"] and prev.get("roll") and not rec.get("roll"):
            continue
        out[ch] = rec
    return out


def needs_pass_reread(b: dict) -> bool:
    """A bill whose saved record predates PASS_RULE: a chamber passed it but the passage is missing,
    or a failed vote on the other chamber's version was read as a failed amendment."""
    tl = [str(t.get("e") or "") for t in b.get("timeline") or []]
    got = b.get("passed") or {}
    if b.get("status") == "law" and not (b.get("outcome") or {}).get("d"):
        return True  # signed, but saved without who and when
    return ((b.get("reached") or 0) >= 4 and not {"H", "S"} <= set(got)) \
        or ("H" not in got and any(re.match(r"\s*passed house\b", e, re.I) for e in tl)) \
        or any(re.search(r"(agree to|concur in) the (house|senate) amendments?\b.*\bfailed\b", e, re.I) for e in tl)


def outcome_from(actions: list[dict], laws: list, status: str, url: str) -> tuple[dict | None, dict]:
    """The outcome block for a law or a vetoed bill, plus the footnotes it cites."""
    acts = sorted(actions, key=lambda a: a.get("actionDate") or "")
    fns: dict[str, dict] = {}
    if laws or status == "law":  # a signed bill waits days or weeks for its law number
        signed = next((a for a in reversed(acts) if SIGNED.search(a.get("text") or "")), None)
        became = next((a for a in reversed(acts) if BECAME.search(a.get("text") or "")), None)
        vetoed = next((a for a in reversed(acts) if VETO.search(a.get("text") or "")), None)
        ln = laws[0].get("number") if laws else None
        if vetoed and not signed:
            d = vetoed.get("actionDate")
            pres = president_on(d)
            o = {"where": "Became law over a veto", "d": (became or {}).get("actionDate") or d, "how": "override"}
        else:
            src = signed or became
            d = (src or {}).get("actionDate")
            pres = president_on(d)
            unsigned = bool(became and not signed and re.search(r"without (the )?(president's )?signature", became.get("text") or "", re.I))
            o = {"where": "Became law without signature" if unsigned else "Signed into law", "d": d, "how": "unsigned" if unsigned else "signed"}
        if pres:
            o.update(pres=pres[0], pp=pres[1], by=pres[0])
        o.update(v="", fn="sig")
        quote = "; ".join(f"{x.get('actionDate')}: {x.get('text').strip()}" for x in (signed, became) if x)
        fns["sig"] = {"t": (quote or "Became law.") + (f" Public Law {ln}." if ln and f"{ln}" not in quote else ""),
                      "src": "Congress.gov, all actions", "u": f"{url}/all-actions" if url else ""}
        return o, fns
    if status == "vetoed":
        vetoed = next((a for a in reversed(acts) if VETO.search(a.get("text") or "")), None)
        if not vetoed:
            return None, fns
        d = vetoed.get("actionDate")
        pres = president_on(d)
        o = {"where": "Vetoed", "d": d, "how": "vetoed", "v": "", "fn": "veto"}
        if pres:
            o.update(pres=pres[0], pp=pres[1], by=pres[0])
        doc = next((HDOC.search(a.get("text") or "") for a in acts if HDOC.search(a.get("text") or "")), None)
        if doc:
            o["msg"] = f"https://www.govinfo.gov/app/details/CDOC-{doc.group(1)}hdoc{doc.group(2)}"
            o["msgLabel"] = f"H. Doc. {doc.group(1)}-{doc.group(2)}"
        # the override vote, if one was held
        # Congress.gov records it more than once; use one that carries the tally
        ovs = [a for a in reversed(acts) if re.search(r"objections of the president to the contrary notwithstanding", a.get("text") or "", re.I)]
        ov = next((a for a in ovs if TALLY.search(a.get("text") or "")), ovs[0] if ovs else None)
        if ov:
            t = TALLY.search(ov.get("text") or "")
            failed = re.search(r"\bfailed\b", ov.get("text") or "", re.I)
            o["v"] = f"Override {'failed' if failed else 'vote'} {t.group(1)}–{t.group(2)}" if t else ""
        fns["veto"] = {"t": f"{d}: {vetoed.get('text').strip()}" + (f" Veto message printed as {o['msgLabel']}." if o.get("msgLabel") else ""),
                       "src": "Congress.gov, all actions", "u": f"{url}/all-actions" if url else ""}
        return o, fns
    return None, fns


MILESTONE = re.compile(
    r"^introduced in|reported|passed|agreed to|cloture|presented to president|signed by president|became public law|vetoed|"
    r"discharge|failed|not invoked|motion to proceed", re.I)


def chamber_of(text: str, action: dict) -> str:
    src = ((action.get("sourceSystem") or {}).get("name") or "").lower()
    if "house" in src:
        return "H"
    if "senate" in src:
        return "S"
    if re.search(r"\bin house\b|house\b", text, re.I):
        return "H"
    if re.search(r"\bin senate\b|senate\b", text, re.I):
        return "S"
    return "—"


TALLY = re.compile(r"(?<![A-Z\d])(\d{1,3})\s*-\s*(\d{1,3})(?!\d)")  # not "CR S4241-4242" page ranges


def timeline_from(actions: list[dict]) -> list[dict]:
    seen, out = set(), []
    numbered = {a.get("actionDate") for a in actions if BECAME.search(a.get("text") or "")}
    for a in sorted(actions, key=lambda a: a.get("actionDate") or ""):
        text = (a.get("text") or "").strip()
        if not text or not MILESTONE.search(text):
            continue
        if SIGNED.search(text) and a.get("actionDate") in numbered:
            continue  # the same day's "Became Public Law" entry says it
        key = (a.get("actionDate"), text[:80])
        if key in seen:
            continue
        seen.add(key)
        m = TALLY.search(text)
        ev = {"d": a.get("actionDate"), "ch": chamber_of(text, a), "e": text[:160], "fn": "cg"}
        if m:
            ev["v"] = f"{m.group(1)}–{m.group(2)}"
        if re.search(r"became public law|^signed by president", text, re.I):
            ev["k"] = "win"
        elif re.search(r"vetoed by president", text, re.I) or (KILL.search(text) and not NOT_KILL.search(text)):
            ev["k"] = "kill"
        out.append(ev)
    return out[-10:]


def parse_member(s: dict) -> dict:
    name = s.get("fullName") or " ".join(x for x in (s.get("firstName"), s.get("lastName")) if x)
    name = re.sub(r"^(Rep\.|Sen\.|Del\.|Resident Commissioner)\s+", "", name or "")
    name = re.sub(r"\s*\[[^\]]*\]\s*$", "", name)
    if "," in name:  # "Arrington, Jodey C." -> "Jodey C. Arrington"
        last, first = [x.strip() for x in name.split(",", 1)]
        name = f"{first} {last}"
    st = s.get("state") or ""
    dist = s.get("district")
    return {"n": name.strip(), "p": (s.get("party") or "")[:1], "s": f"{st}-{dist}" if dist not in (None, "", 0) else st}


# ---------------------------------------------------------------- bills

def fetch_bill(congress: int, btype: str, number: int, swap: str | None = None) -> dict:
    """One bill from Congress.gov. `swap` (YYYY-MM-DD) marks a vehicle: its number started
    carrying another bill's text that day, so status and passages count only actions from
    then on, and what happened before is kept apart under "orig"."""
    path = f"bill/{congress}/{btype}/{number}"
    b = (api(path).get("bill")) or {}
    actions = api_all(f"{path}/actions", "actions")
    return bill_from(congress, btype, number, b, actions, api_all(f"{path}/cosponsors", "cosponsors"), swap)


def bill_from(congress: int, btype: str, number: int, b: dict, actions: list[dict], cos: list[dict], swap: str | None = None) -> dict:
    pre = [a for a in actions if swap and (a.get("actionDate") or "") < swap]
    post = [a for a in actions if not swap or (a.get("actionDate") or "") >= swap]
    cos = [c for c in cos or [] if not c.get("sponsorshipWithdrawnDate")]
    split = {"t": len(cos), "d": 0, "r": 0, "i": 0}
    states = set()
    for c in cos:
        p = (c.get("party") or "").upper()[:1]
        split["d" if p == "D" else "r" if p == "R" else "i"] += 1
        if c.get("state"):
            states.add(str(c["state"]).upper())
    split["st"] = sorted(states)  # cosponsors' states, for searching by state
    names = []
    for c in cos:
        m = parse_member(c)
        names.append([m["n"], m["p"], m["s"], 1 if c.get("isOriginalCosponsor") else 0])
    sponsors = b.get("sponsors") or []
    laws = b.get("laws") or []
    out = {
        "congress": congress, "type": btype, "number": number,
        "num": f"{TYPE_LABEL.get(btype, btype.upper())} {number}",
        "title": b.get("title") or "",
        "introduced": b.get("introducedDate"),
        "sponsor": parse_member(sponsors[0]) if sponsors else None,
        "cosponsors": split,
        "cosnames": names,
        "area": AREA_MAP.get(((b.get("policyArea") or {}).get("name") or ""), (b.get("policyArea") or {}).get("name") or "Other"),
        "latest": b.get("latestAction") or {},
        "url": congress_url(congress, btype, number),
        "timeline": timeline_from(actions),
        **derive(post, laws),
    }
    if swap:
        out["strong"] = derive(actions, laws)["strong"]
        for ev in out["timeline"]:
            if (ev.get("d") or "") < swap:
                ev["pre"] = 1
        # both chambers passing the new text counts even when the second one "agreed to the amendment"
        pp = passages(post)
        if "H" in pp and "S" in pp:
            out["reached"] = max(out["reached"], 4)
        out["orig"] = {"title": out["title"], "sponsor": out["sponsor"], "area": out["area"],
                       "cosponsors": {k: v for k, v in split.items() if k != "st"}}
        if passages(pre):
            out["orig"]["passed"] = passages(pre)
    if laws:
        ln = laws[0].get("number")
        out["law"] = f"Pub. L. {ln}" if ln else "Public law"
    passed = passages(post)
    if passed:
        out["passed"] = passed
    outcome, fns = outcome_from(post, laws, out["status"], out["url"])
    if outcome:
        out["outcome"] = outcome
    if fns:
        out["fns"] = fns
    return out


LAW_TYPES = ("hr", "s", "hjres", "sjres")  # simple/concurrent resolutions don't become law


def list_updated(congress: int, since: dt.datetime | None, cap: int = 3000) -> list[dict] | None:
    """Bills in this Congress updated since `since` (all of them if None). None on failure."""
    params = {"sort": "updateDate desc"}
    if since:
        params["fromDateTime"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        return api_all(f"bill/{congress}", "bills", cap=cap, **params)
    except Exception as e:  # noqa: BLE001
        warn(f"bill listing failed: {e}")
        return None


def fresh_rollcall_bills(votes: dict, congress: int, tracked: dict, queue: list) -> list[str]:
    """Bills that just got a floor roll call (the House Clerk posts the same day) but aren't
    tracked, including ones dropped earlier for having no floor action. Each roll call date is
    looked at once per bill (tracked["rcSeen"]), so a bill that still doesn't qualify isn't
    re-queued every run."""
    seen = tracked.setdefault("rcSeen", {})
    out = []
    for v in (votes or {}).get("house", []) + (votes or {}).get("senate", []):
        m = re.match(r"^([A-Z]+)\s*(\d+)$", str((v or {}).get("measure") or "").upper())
        d = str((v or {}).get("d") or "")[:10]
        if not m or not d or m.group(1).lower() not in LAW_TYPES:
            continue
        if d < first_day_of(congress):
            continue  # last Congress's vote: the same number is a different bill now
        bid = bill_id(congress, m.group(1), int(m.group(2)))
        if bid in tracked["bills"] or bid in queue or seen.get(bid, "") >= d:
            continue
        seen[bid] = d
        if bid not in out:
            out.append(bid)
    for k in sorted(seen, key=lambda k: seen[k])[:-200]:
        del seen[k]  # keep the newest 200
    return out


def is_candidate(item: dict) -> bool:
    text = ((item.get("latestAction") or {}).get("text") or "")
    if (item.get("type") or "").lower() not in LAW_TYPES:
        return False
    if re.search(r"referred to", text, re.I) and not re.search(r"received in the", text, re.I):
        return False  # sitting in its first committee
    return bool(CANDIDATE.search(text))


def item_id(congress: int, item: dict) -> str | None:
    try:
        return bill_id(congress, item.get("type") or "", int(item.get("number")))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- votes

def senate_votes(congress: int, session: int, none_yet: bool = False) -> list[dict] | None:
    """Senate roll calls from Voteview (UCLA), which publishes them for reuse.

    senate.gov answers automated clients with 403 from both GitHub and a home
    connection, so we don't ask it. Voteview usually lags a vote by a few hours.
    """
    url = f"https://voteview.com/static/data/out/rollcalls/S{congress}_rollcalls.csv"
    try:
        rows = list(csv.DictReader(io.StringIO(_get(url, timeout=60).decode("utf-8-sig"))))
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", "")
        if code == 404 and none_yet:
            return []  # a new Congress: Voteview has no file until the first vote
        warn(f"Senate votes (Voteview) unavailable ({e.__class__.__name__} {code})".strip())
        return None
    out = []
    for r in rows:
        if (r.get("chamber") or "Senate") != "Senate" or str(r.get("session") or session) != str(session):
            continue
        num = (r.get("clerk_rollnumber") or r.get("rollnumber") or "").strip()
        n = int(float(num)) if num.replace(".", "", 1).isdigit() else num
        def cnt(k: str) -> str:
            v = (r.get(k) or "").strip()
            return str(int(float(v))) if v.replace(".", "", 1).isdigit() else v
        desc = re.sub(r"\s+", " ", html.unescape(r.get("vote_desc") or r.get("dtl_desc") or "").strip())
        out.append({
            "ch": "S", "n": n, "d": (r.get("date") or "").strip()[:10],
            "q": re.sub(r"\s+", " ", (r.get("vote_question") or "").strip()),
            "measure": (r.get("bill_number") or "").strip(),
            "issue": (r.get("bill_number") or "").strip(),
            "title": desc[:600],
            "result": (r.get("vote_result") or "").strip(),
            "y": cnt("yea_count"), "n_": cnt("nay_count"),
            "u": f"https://www.senate.gov/legislative/LIS/roll_call_votes/vote{congress}{session}/vote_{congress}_{session}_{n:05d}.htm" if isinstance(n, int) else "",
        })
    out.sort(key=lambda x: (x["d"], x["n"] if isinstance(x["n"], int) else 0), reverse=True)
    return out[:60]


def _num(x) -> int:
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def house_vote_detail(congress: int, session: int, num) -> dict | None:
    """Question and yea/nay totals for one House roll call. Field names are read
    defensively (the endpoint is beta); None if nothing usable came back."""
    page = api(f"house-vote/{congress}/{session}/{num}")
    item = next((v for v in page.values() if isinstance(v, dict)), page)
    q = item.get("voteQuestion") or item.get("question") or ""
    y = n = 0
    seen = False
    for t in item.get("votePartyTotal") or item.get("partyTotals") or []:
        if isinstance(t, dict):
            seen = True
            y += _num(t.get("yeaTotal") or t.get("yea"))
            n += _num(t.get("nayTotal") or t.get("nay"))
    if not seen and ("yeaTotal" in item or "nayTotal" in item):
        seen, y, n = True, _num(item.get("yeaTotal")), _num(item.get("nayTotal"))
    if not q and not seen:
        return None
    return {"q": q, "y": str(y) if seen else "", "n": str(n) if seen else ""}


def bill_title(congress: int, measure: str, cache: dict) -> str:
    """Title of any measure named in a vote (bills, resolutions), cached forever."""
    m = re.match(r"^\s*([A-Z]+)\s*0*(\d+)\s*$", (measure or "").upper().replace(".", ""))
    if not m or m.group(1) == "PN":
        return ""
    key = f"{congress}-{m.group(1).lower()}{m.group(2)}"
    if key not in cache:
        try:
            cache[key] = ((api(f"bill/{congress}/{m.group(1).lower()}/{m.group(2)}").get("bill")) or {}).get("title") or ""
        except Exception as e:  # noqa: BLE001
            warn(f"title for {measure}: {e}")
            return ""
    return cache[key]


# ---------------------------------------------------------------- House roll calls (Clerk)
# The House Clerk posts each roll call as XML within minutes (clerk.house.gov/evs/<year>/roll<n>.xml).
# Congress.gov's House vote feed stopped at roll 306 (Sept 15, 2026), so the Clerk is the source
# and Congress.gov the fallback. Polite: identifying User-Agent, and each check asks only for the
# next roll number (one small request when nothing is new).
CLERK = "https://clerk.house.gov/evs"
CLERK_NEW_PER_RUN = 40


def clerk_measure(legis: str) -> str:
    """Clerk "H RES 1234" -> "HRES 1234"; quorum calls and the like -> ""."""
    m = re.match(r"^\s*([A-Z][A-Z .]*?)\s*0*(\d+)\s*$", (legis or "").upper())
    return f"{re.sub(r'[ .]', '', m.group(1))} {m.group(2)}" if m else ""


def parse_clerk_vote(xml: bytes) -> dict | None:
    """One Clerk roll call XML -> a vote row like the ones on the site, or None if it doesn't read."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    md = root.find("vote-metadata")
    if md is None:
        return None
    t = lambda k: re.sub(r"\s+", " ", (md.findtext(k) or "")).strip()  # noqa: E731
    try:
        num = int(t("rollcall-num"))
        day = dt.datetime.strptime(t("action-date"), "%d-%b-%Y").date()
    except ValueError:
        return None
    tot = md.find("vote-totals/totals-by-vote")
    tv = (lambda k: (tot.findtext(k) or "").strip()) if tot is not None else (lambda k: "")
    party = {}
    for tp in md.findall("vote-totals/totals-by-party"):
        k = {"republican": "R", "democratic": "D", "independent": "I"}.get((tp.findtext("party") or "").strip().lower())
        try:
            if k:
                party[k] = [int(tp.findtext(f) or 0) for f in ("yea-total", "nay-total", "present-total", "not-voting-total")]
        except ValueError:
            pass
    # a Speaker election has names instead of yeas and nays
    cands = []
    for c in md.findall("vote-totals/totals-by-candidate"):
        name, n = (c.findtext("candidate") or "").strip(), (c.findtext("candidate-total") or "").strip()
        if name and n.isdigit() and int(n) and name.lower() not in ("present", "not voting"):
            cands.append([name, int(n)])
    extra = {"c": sorted(cands, key=lambda x: -x[1])} if cands else {}
    return {"ch": "H", "n": num, **extra, "p": party, "d": day.isoformat(), "type": t("vote-type").title(),
            "q": t("vote-question"), "measure": clerk_measure(t("legis-num")), "title": t("vote-desc"),
            "result": t("vote-result"), "y": tv("yea-total"), "n_": tv("nay-total"),
            "u": f"https://clerk.house.gov/Votes/{day.year}{num}"}


def clerk_answers(year: int, newest: int, fetch) -> bool:
    """Whether the Clerk's site is up, asked with a roll call that's known to exist."""
    try:
        return parse_clerk_vote(fetch(f"{CLERK}/{year}/roll{newest:03d}.xml" if newest else f"{CLERK}/{year - 1}/roll001.xml")) is not None
    except Exception:  # noqa: BLE001
        return False


def clerk_house_votes(now: dt.datetime, state: dict, prev: list[dict], fetch=None) -> list[dict]:
    """The 60 newest House roll calls of this session. Keeps what's already known (from earlier
    runs or the previous site data) and asks the Clerk only for roll numbers after the newest."""
    fetch = fetch or (lambda u: _get(u, timeout=30))
    congress, session = congress_now(now)
    year = int(first_day_of(congress)[:4]) + session - 1  # Jan 1-2 still belong to last year's roll calls
    cache = state.setdefault("clerkVotes", {})
    for k in [k for k in cache if not k.startswith(f"{year}-")]:
        del cache[k]  # last year's roll numbers start over
    for v in prev or []:  # seed from what the site already shows
        if v.get("n") and str(v.get("d", "")).startswith(str(year)):
            cache.setdefault(f"{year}-{v['n']}", v)
    n = max([int(k.split("-")[1]) for k in cache] or [0])
    for _ in range(CLERK_NEW_PER_RUN):
        try:
            body = fetch(f"{CLERK}/{year}/roll{n + 1:03d}.xml")
        except urllib.error.HTTPError as e:
            # Not posted yet. Since late December 2026 the Clerk doesn't always say so with a 404, so any
            # refusal counts as "no such vote yet" as long as a vote that does exist still loads
            if e.code == 404 or clerk_answers(year, n, fetch):
                break
            raise
        v = parse_clerk_vote(body)
        if not v or v["n"] != n + 1:
            break
        cache[f"{year}-{v['n']}"] = v
        n += 1
    out = sorted(cache.values(), key=lambda x: (x["d"], x["n"] or 0), reverse=True)[:60]
    keep = {f"{year}-{v['n']}" for v in out}
    for k in [k for k in cache if k not in keep]:
        del cache[k]
    return out


def house_with_fallback(congress: int, session: int, now: dt.datetime, state: dict, prev: list[dict]) -> list[dict]:
    """House roll calls from the Clerk; Congress.gov if the Clerk can't be reached; else keep what we had."""
    try:
        got = clerk_house_votes(now, state, prev)
        DOWN["clerk"] = False
        return got
    except Exception as e:  # noqa: BLE001
        DOWN["clerk"] = True
        warn(f"House Clerk roll calls unavailable ({e.__class__.__name__} {getattr(e, 'code', '')}".rstrip() + "); trying Congress.gov")
    newest = lambda vs: max((str(v.get("d") or "") for v in vs or []), default="")
    got = house_votes(congress, session, state)
    return got if got and newest(got) >= newest(prev) else prev  # Congress.gov's feed can be months behind


def house_votes(congress: int, session: int, state: dict | None = None) -> list[dict]:
    """Congress.gov House roll call endpoint (beta). Parsed defensively.

    The list only gives the vote type, so each roll call's question and tally
    come from its own record, fetched once and cached in tracked.json.
    """
    state = state if state is not None else {}
    vcache = state.setdefault("houseVotes", {})
    tcache = state.setdefault("titles", {})
    try:
        page = api(f"house-vote/{congress}/{session}", limit=60)
    except Exception as e:  # noqa: BLE001
        warn(f"House votes unavailable ({e})")
        return []
    items = next((page[k] for k in page if isinstance(page[k], list)), [])
    out = []
    for v in items:
        if not isinstance(v, dict):
            continue
        num = v.get("rollCallNumber") or v.get("rollNumber")
        leg = " ".join(str(x) for x in (v.get("legislationType"), v.get("legislationNumber")) if x)
        key = f"{congress}-{session}-{num}"
        if num and key not in vcache:
            try:
                det = house_vote_detail(congress, session, num)
                if det:
                    vcache[key] = det
            except Exception as e:  # noqa: BLE001
                warn(f"House roll {num}: {e}")
        det = vcache.get(key) or {}
        out.append({
            "ch": "H", "n": num, "d": (v.get("startDate") or v.get("date") or "")[:10],
            "type": v.get("voteType") or "",
            "q": det.get("q") or v.get("voteQuestion") or v.get("question") or v.get("voteType") or "",
            "measure": leg, "title": bill_title(congress, leg, tcache) if leg else "",
            "result": v.get("result") or "",
            "y": det.get("y", ""), "n_": det.get("n", ""),
            "u": f"https://clerk.house.gov/Votes/{(v.get('startDate') or '')[:4]}{num}" if num else "",
        })
    out.sort(key=lambda x: (x["d"], x["n"] or 0), reverse=True)
    return out[:60]


VOTE_TYPES = {"HR": "hr", "S": "s", "HJRES": "hjres", "SJRES": "sjres"}


def rollcall_bills(congress: int) -> set[str] | None:
    """Every bill or joint resolution with a roll call in either chamber this Congress.

    A bill can fail or pass on a recorded vote and then pick up a later routine
    action, so its latest action alone can hide the vote. This catches those.
    None if either source fails, so a partial list never looks complete.
    """
    found: set[str] = set()
    def add(raw: str) -> None:
        m = re.match(r"^\s*([A-Z]+)\s*0*(\d+)\s*$", (raw or "").upper().replace(".", ""))
        if m and m.group(1) in VOTE_TYPES:
            found.add(bill_id(congress, VOTE_TYPES[m.group(1)], int(m.group(2))))
    try:
        for session in (1, 2):
            off = 0
            while off < 3000:
                try:
                    page = api(f"house-vote/{congress}/{session}", limit=250, offset=off)
                except RuntimeError as e:
                    if " API 404 " not in str(e):
                        raise
                    break  # that session hasn't started
                items = next((page[k] for k in page if isinstance(page[k], list)), [])
                for v in items:
                    if isinstance(v, dict):
                        add(f"{v.get('legislationType') or ''}{v.get('legislationNumber') or ''}")
                if len(items) < 250:
                    break
                off += 250
        url = f"https://voteview.com/static/data/out/rollcalls/S{congress}_rollcalls.csv"
        try:
            body = _get(url, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            body = b""  # no Senate votes yet this Congress
        for r in csv.DictReader(io.StringIO(body.decode("utf-8-sig"))):
            if (r.get("chamber") or "Senate") == "Senate":
                add(r.get("bill_number") or "")
    except Exception as e:  # noqa: BLE001
        warn(f"roll call discovery failed: {e}")
        return None
    return found


def senate_with_backoff(congress: int, session: int, now: dt.datetime, state: dict, previous: list) -> list:
    """Ask for Senate votes at most once per backoff window after a failure.

    1st failure waits 1h, then 2h, 4h, 8h, 16h, capped at 24h. One success resets it.
    While waiting, the last good list is kept.
    """
    b = state.setdefault("senateBackoff", {"failures": 0, "nextTry": None})
    if b.get("nextTry") and now < dt.datetime.fromisoformat(b["nextTry"]):
        print(f"Senate votes: backing off until {b['nextTry']}")
        return previous
    got = senate_votes(congress, session, none_yet=not previous)
    DOWN["voteview"] = got is None
    if got is None:
        b["failures"] = int(b.get("failures") or 0) + 1
        wait = min(2 ** (b["failures"] - 1), 24)
        b["nextTry"] = (now + dt.timedelta(hours=wait)).isoformat(timespec="seconds")
        print(f"Senate votes: failure {b['failures']}, next try in {wait}h")
        return previous
    b["failures"], b["nextTry"] = 0, None
    return got


# ---------------------------------------------------------------- what a bill does (CRS)
# Congress.gov carries bill summaries written by the Congressional Research Service. The site
# shows their first sentence or two. Fetched in small batches, newest action first, and checked
# again when a bill has a newer action; a problem here never touches the bills themselves.
SUMMARY_PER_RUN = 40
SUMMARY_BUDGET_S = 120


def summary_text(html_text: str, sentences: int = 2, cap: int = 320) -> str:
    """CRS summary HTML -> its first sentence or two, plain text."""
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", html_text or "")
    paras = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", p))).strip() for p in re.split(r"(?i)</p>|<br\s*/?>", t)]
    paras = [p for p in paras if p]
    if len(paras) > 1 and not re.search(r"[.;:]$", paras[0]):
        paras = paras[1:]  # a bold title line comes first
    body = " ".join(paras)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z(])", body)
    out = ""
    for part in parts[:sentences]:
        if out and len(out) + len(part) + 1 > cap:
            break
        out = f"{out} {part}".strip()
    return out if len(out) <= cap else out[:cap].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def latest_summary(items: list[dict]) -> dict | None:
    items = [x for x in items or [] if (x or {}).get("text")]
    return max(items, key=lambda x: (x.get("actionDate") or "", x.get("updateDate") or "")) if items else None


def split_cosponsors(bills: list[dict], path: Path) -> bool:
    """Move each bill's cosponsor names out of the ledger into their own file. True if the file changed."""
    old = load_json(path, {})
    store = {}
    for b in bills:
        names = b.pop("cosnames", None)
        if names is not None:
            store[b["id"]] = names
        elif b["id"] in old:
            store[b["id"]] = old[b["id"]]
    if store == old:
        return False
    path.write_text(json.dumps(store, separators=(",", ":"), ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    return True


def refresh_summaries(bills: list[dict], store: dict, today: str, fetch=None, clock=time.monotonic) -> bool:
    """Fill in or update summaries for bills that need one. True if anything changed."""
    fetch = fetch or (lambda c, t, n: api(f"bill/{c}/{t}/{n}/summaries", limit=50).get("summaries") or [])
    # a vehicle's summary is the one for the bill it carries
    src = lambda b: (b.get("vehicle") or {}).get("carries") if (b.get("vehicle") or {}).get("orig") else b["id"]  # noqa: E731
    def needs(b):
        have = store.get(b["id"]) or {}
        return (not have or have.get("checked", "") < str((b.get("latest") or {}).get("actionDate") or "")[:10]
                or have.get("of", b["id"]) != src(b))
    todo = sorted((b for b in bills if needs(b)), key=lambda b: str((b.get("latest") or {}).get("actionDate") or ""), reverse=True)
    changed, fails, start = False, 0, clock()
    for b in todo[:SUMMARY_PER_RUN]:
        if clock() - start > SUMMARY_BUDGET_S or fails >= 2:
            break
        m = re.match(r"^(\d+)-([a-z]+)(\d+)$", src(b) or "")
        if not m:
            continue
        try:
            s = latest_summary(fetch(int(m.group(1)), m.group(2), int(m.group(3))))
            fails = 0
        except Exception:  # noqa: BLE001
            fails += 1
            continue
        rec = {"checked": today}
        if src(b) != b["id"]:
            rec["of"] = src(b)
        if s:
            rec.update(t=summary_text(s.get("text") or ""), d=(s.get("actionDate") or "")[:10], v=(s.get("actionDesc") or "").strip())
        if store.get(b["id"]) != rec:
            store[b["id"]], changed = rec, True
    return changed


# ---------------------------------------------------------------- what's coming to the floor
# House: the Majority Leader's weekly schedule (docs.house.gov). Only bills under a rule and
# other items such as privileged resolutions; routine suspension bills are left out.
# Senate: cloture filings on legislation in tracked bills' actions; the vote comes the second
# day after filing, or the Senate's next session day after that.
HFLOOR = "https://docs.house.gov/floor/Download.aspx?file=/billsthisweek/{d}/{d}.xml"
HFLOOR_PAGE = "https://docs.house.gov/floor/Default.aspx?date={d}"


def floor_week(now: dt.datetime, house_days: set[str] | None = None) -> dt.date:
    """Monday of the week to show: this week, or next week from Saturday on, unless the House
    still meets this weekend (Sunday, Jan 3, 2027 is in the file for the week of Dec 28)."""
    d = now.astimezone(CT).date()
    if d.weekday() >= 5 and any((d + dt.timedelta(days=i)).isoformat() in (house_days or ()) for i in range(7 - d.weekday())):
        return d - dt.timedelta(days=d.weekday())
    return d - dt.timedelta(days=d.weekday()) + dt.timedelta(days=7 if d.weekday() >= 5 else 0)


def floor_id(num: str, congress: int) -> str:
    """"H.R. 1013" -> "119-hr1013"; an unnumbered "H. Res. ___" -> ""."""
    m = re.match(r"^([A-Za-z]+)(\d+)$", re.sub(r"[.\s]", "", num or ""))
    return f"{congress}-{m.group(1).lower()}{m.group(2)}" if m else ""


def parse_house_floor(xml: bytes, congress: int) -> dict | None:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    if root.tag != "floorschedule" or not (root.get("week-date") or "")[:10]:
        return None
    week = root.get("week-date")[:10]
    items = []
    for cat in root.findall("category"):
        typ = (cat.get("type") or "").lower()
        if "suspension" in typ:
            continue
        how = "rule" if "pursuant to a rule" in typ else "other"
        for it in cat.iter("floor-item"):
            if (it.get("remove-date") or "").strip():
                continue
            num = re.sub(r"\s+", " ", it.findtext("legis-num") or "").strip()
            text = re.sub(r"\s+", " ", it.findtext("floor-text") or "").strip()
            if not text or text.startswith("[") or re.match(r"providing for (the )?consideration", text, re.I):
                continue  # a note to readers, or the rule itself: not a decision on anything
            items.append({"num": num if re.search(r"\d", num) else "", "id": floor_id(num, congress), "t": text[:200], "how": how})
    return {"week": week, "items": items, "u": f"https://docs.house.gov/floor/Default.aspx?date={week}"}


def nothing_scheduled(week: str, fetch, house_days: set[str] | None) -> bool:
    """The House is out that week, or its own page says no schedule is posted."""
    monday = dt.date.fromisoformat(week)
    if house_days is not None and not any((monday + dt.timedelta(days=i)).isoformat() in house_days for i in range(7)):
        return True
    try:
        return b"no schedule is available" in fetch(HFLOOR_PAGE.format(d=week)).lower()
    except Exception:  # noqa: BLE001
        return False


def house_floor(now: dt.datetime, congress: int, prev: dict | None, fetch=None, house_days: set[str] | None = None) -> dict | None:
    """This week's House floor schedule. Never last week's; the last good copy if the site fails.
    With nothing posted the file isn't always a plain 404, so an unreadable answer only counts as
    an outage when something should be there."""
    fetch = fetch or (lambda u: _get(u, timeout=30))
    monday = floor_week(now, house_days)
    week = monday.isoformat()
    # The week of Dec 28, 2026 held one House day, Jan 3, so its file listed the new Congress's bills
    # while still calling itself the 119th's. The House's next day that week decides whose numbers they are
    ahead = [d for i in range(7) if (d := monday + dt.timedelta(days=i)).isoformat() in (house_days or ()) and d >= now.astimezone(CT).date()]
    if ahead:
        congress = max(congress, current_congress(ahead[0])[0])
    prev = prev if (prev or {}).get("week") == week else None
    try:
        body = fetch(HFLOOR.format(d=week.replace("-", "")))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            DOWN["hfloor"] = False
            return None  # nothing posted for that week (the House is out)
        got = None
    except Exception:  # noqa: BLE001
        got = None
    else:
        got = parse_house_floor(body, congress)
    if got is None and nothing_scheduled(week, fetch, house_days):
        DOWN["hfloor"] = False
        return prev
    DOWN["hfloor"] = got is None
    return got if got is not None else prev


CLOTURE_FILED = re.compile(r"^cloture motion on (the motion to proceed to )?the measure presented in senate", re.I)
CLOTURE_DONE = re.compile(r"cloture\b.*\b(invoked|withdrawn|vitiated)|cloture on .*\bnot invoked", re.I)


def senate_cloture_ahead(bills: list[dict], senate_days: set[str], today: dt.date) -> list[dict]:
    """Cloture filings on tracked bills still waiting for their vote, with the expected date."""
    out = []
    for b in bills:
        if b.get("status") in ("killed", "law", "vetoed"):
            continue  # decided; a filing and its failed vote can share a date, in either order
        tl = sorted((t for t in b.get("timeline") or [] if t.get("d")), key=lambda t: t["d"])
        filed = None
        for t in tl:
            e = t.get("e") or ""
            if CLOTURE_FILED.search(e):
                filed = t
            elif filed and CLOTURE_DONE.search(e) and t["d"] >= filed["d"]:
                filed = None
        if not filed:
            continue
        try:
            d = dt.date.fromisoformat(filed["d"][:10]) + dt.timedelta(days=2)
        except ValueError:
            continue
        later = sorted(x for x in senate_days if x >= d.isoformat())
        exp = later[0] if later else d.isoformat()
        if exp < today.isoformat():
            continue  # it didn't happen when expected; don't guess
        c = str(b.get("id") or "").split("-")[0]
        if (dt.date.fromisoformat(exp) - d).days > 60 or (c.isdigit() and exp >= first_day_of(int(c) + 1)):
            continue  # an old filing that never got its vote, or one its Congress won't live to see
        out.append({"id": b["id"], "num": b.get("num") or "", "filed": filed["d"][:10], "expected": exp,
                    "on": "motion to proceed" if "motion to proceed" in filed["e"].lower() else "the bill"})
    return sorted(out, key=lambda x: x["expected"])


# ---------------------------------------------------------------- calendar

def session_days(ranges: list[dict]) -> set[str]:
    days = set()
    for r in ranges or []:
        try:
            d, end = dt.date.fromisoformat(r["f"]), dt.date.fromisoformat(r["t"])
        except (KeyError, ValueError):
            continue
        while d <= end:
            if d.weekday() < 5 or r["f"] == r["t"]:  # a single listed day counts even on a weekend
                days.add(d.isoformat())
            d += dt.timedelta(days=1)
    return days


BILLS_EVERY_H = {True: 5, False: 20}  # in session about four times a day, in recess about once
VOTES_OFF_H = 6  # off the calendar, votes are still checked this often: chambers stay late and meet on weekends


def plan(mode: str, now: dt.datetime, cal: dict, last_bills: str | None = None, last_votes: str | None = None) -> tuple[bool, bool]:
    """(refresh_bills, refresh_votes). GitHub drops many scheduled runs (often only a pair
    every 4-6 hours), so bills are due by time since the last good check rather than only in
    set hours, which a dropped run would skip entirely. Votes are checked on every run that
    happens between 8 AM and 11 PM on session days, and a few times a day otherwise."""
    if mode == "full":
        return True, True
    if mode == "votes":
        return False, True
    if mode == "offline":
        return False, False
    local = now.astimezone(CT)
    today = local.date().isoformat()
    in_session = today in session_days(cal.get("house")) | session_days(cal.get("senate"))
    hour = local.hour
    def hours_since(last: str | None) -> float:
        try:
            return (now - dt.datetime.fromisoformat(last)).total_seconds() / 3600 if last else float("inf")
        except ValueError:
            return float("inf")
    age = hours_since(last_bills)
    votes = 8 <= hour <= 23 and (in_session or hours_since(last_votes) >= VOTES_OFF_H)
    bills = 6 <= hour <= 23 and age >= BILLS_EVERY_H[in_session]
    return bills, votes


# ---------------------------------------------------------------- merge + write

def merge(auto: dict | None, cur: dict | None) -> dict:
    b = dict(auto or {})
    cur = cur or {}
    for k, v in cur.items():
        if v in (None, "", [], {}):
            continue
        b[k] = v
    # outcome: curated fields win one by one, so a curated note in "by" keeps the fetched president
    ao, co = (auto or {}).get("outcome"), cur.get("outcome")
    if isinstance(ao, dict) and isinstance(co, dict):
        b["outcome"] = {**ao, **{k: v for k, v in co.items() if v not in (None, "")}}
        if co.get("fn") and ao.get("fn") and co["fn"] != ao["fn"]:
            b["outcome"]["fn2"] = ao["fn"]  # keep citing the signing action too
    fns = {**((auto or {}).get("fns") or {}), **(cur.get("fns") or {})}
    if b.get("url"):
        fns.setdefault("cg", {"t": "Bill text, actions and cosponsors.", "src": "Congress.gov", "u": b["url"]})
    b["fns"] = fns
    b["auto"] = not bool(cur)
    return b


BREAKER_LIMIT = 3  # bills in a row that fail before a run stops downloading


BILL_BUDGET_MIN = 7  # bill downloads stop after this long; the job's limit is 15 minutes


class Breaker:
    """Stops a run from spending its whole time limit on an API that isn't answering: after
    `limit` failures in a row, or once `budget` seconds are used up (a half-working API
    resets the failure count with each success while every timeout costs a minute or more)."""

    def __init__(self, limit: int, budget: float | None = None, clock=time.monotonic):
        self.limit, self.run, self.tripped = limit, 0, False
        self.clock = clock
        self.deadline = clock() + budget if budget else None
        self.out_of_time = False
        self.failed: set[str] = set()
        self.skipped: set[str] = set()

    def stop(self) -> bool:
        """True once this run should stop downloading."""
        if not self.out_of_time and self.deadline is not None and self.clock() >= self.deadline:
            self.out_of_time = True
        return self.tripped or self.out_of_time

    @property
    def struggling(self) -> bool:
        """Congress.gov is effectively down: failures in a row, or out of time with failures."""
        return self.tripped or (self.out_of_time and bool(self.failed))

    def fail(self, bid: str) -> None:
        self.failed.add(bid)
        self.run += 1
        self.tripped = self.tripped or self.run >= self.limit

    def ok(self) -> None:
        self.run = 0


def requeue(batch: list[str], breaker: Breaker) -> list[str]:
    """Bills to try again next run: the ones that failed or were skipped."""
    return [b for b in batch if b in breaker.failed or b in breaker.skipped]


OUTAGE_SHOW_MIN = 20  # minutes: the next run (about 30 minutes later) failing too means it isn't a blip


def outage_state(since: str | None, down: bool | None, now: dt.datetime, shown: dict | None) -> tuple[str | None, dict | None]:
    """Track a Congress.gov outage across runs: (start time to keep in tracked.json, the
    ledger's note for visitors or None). `down` is None when this run didn't check. The note
    appears only once a later run also fails, and its value never changes during an outage,
    so an outage costs two site commits (start and end) and a one-run blip costs none."""
    if down is False:
        return None, None
    if down is None:
        return since, shown if since else None
    since = since or now.isoformat(timespec="seconds")
    try:
        age = (now - dt.datetime.fromisoformat(since)).total_seconds() / 60
    except ValueError:
        since, age = now.isoformat(timespec="seconds"), 0
    return since, ({"since": since} if age >= OUTAGE_SHOW_MIN else None)


# Sources we sync from. Each one that fails marks itself down for this run; the outage note
# shows a source once a later check fails too, and clears on its first good check.
OUTAGE_SOURCES = ("congress", "clerk", "voteview", "hfloor")
DOWN: dict[str, bool] = {}  # this run: source -> failed?  (absent means this run didn't ask it)


def outages(since: dict, shown: dict, down: dict, now: dt.datetime) -> tuple[dict, dict]:
    """Per source: (start times to keep in tracked.json, sources the site should mention)."""
    keep, note = {}, {}
    for src in OUTAGE_SOURCES:
        s, n = outage_state((since or {}).get(src), down.get(src), now,
                            {"since": shown[src]} if (shown or {}).get(src) else None)
        if s:
            keep[src] = s
        if n:
            note[src] = n["since"]
    return keep, note


def shown_outages(prev_outage: dict | None) -> dict:
    """The sources the site showed last time; older data only had Congress.gov's start time."""
    o = prev_outage or {}
    return dict(o.get("sources") or ({"congress": o["since"]} if o.get("since") else {}))


def data_changed(new: str, old: str) -> bool:
    """Whether a rebuilt ledger differs from the last one in its data, so the hourly refresh
    doesn't commit (and redeploy the site) for a new timestamp or run warnings alone."""
    def core(t: str):
        try:
            d = json.loads(t)
        except ValueError:
            return t
        if isinstance(d, dict):
            d.pop("generatedAt", None)
            d.pop("warnings", None)
        return d
    return core(new) != core(old)


# --- vehicle swaps: a bill's number carrying a different bill's text ----------------------
BILL_ID = re.compile(r"^(\d+)-([a-z]+)(\d+)$")
SOURCE_NAMES = {"dailypress.senate.gov": "Senate Daily Press", "periodicalpress.senate.gov": "Senate Periodical Press Gallery",
                "congress.gov": "Congress.gov",
                "senate.gov": "U.S. Senate", "clerk.house.gov": "Clerk of the House"}


def bill_num(bid: str) -> str:
    """"119-s5653" -> "S. 5653"."""
    m = BILL_ID.match(bid or "")
    return f"{TYPE_LABEL.get(m.group(2), m.group(2).upper())} {m.group(3)}" if m else bid


def source_name(url: str) -> str:
    host = re.sub(r"^www\.", "", urllib.parse.urlparse(url or "").netloc.lower())
    return SOURCE_NAMES.get(host) or host or "Source"


def load_vehicles(raw: dict) -> dict[str, dict]:
    """{vehicle bill id: entry} from data/vehicles.json, skipping entries that don't read."""
    out = {}
    for e in (raw or {}).get("vehicles") or []:
        bid, carries = (e or {}).get("bill") or "", (e or {}).get("carries") or ""
        since, src = (e or {}).get("since") or "", (e or {}).get("source") or ""
        if not BILL_ID.match(bid) or not BILL_ID.match(carries):
            warn(f"vehicles.json: bill and carries need ids like 119-hr2347 (got {bid!r}, {carries!r})")
            continue
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since) or not src.startswith("https://"):
            warn(f"vehicles.json: {bid} needs since (YYYY-MM-DD) and an https source")
            continue
        out[bid] = e
    return out


def vehicle_note(e: dict) -> tuple[dict, dict]:
    """(the bill's "vehicle" field, its footnote) for one vehicles.json entry."""
    d = dt.date.fromisoformat(e["since"])
    num = bill_num(e["carries"])
    v = {"carries": e["carries"], "num": num, "label": (e.get("label") or "").strip(), "since": e["since"], "fn": "veh"}
    aka = [str(x).strip() for x in e.get("aka") or [] if str(x).strip()]
    if aka:
        v["aka"] = aka  # other names people search for it by
    fn = {"src": source_name(e["source"]), "t": f"vehicle for {num} since {d:%b} {d.day}, {d.year}", "u": e["source"]}
    return v, fn


def carry(vehicle: dict, carried: dict, label: str = "") -> dict:
    """The vehicle as the bill it now carries: the carried bill's title, authors and topic,
    with the vehicle's own floor record (status, passages, timeline) and its old identity
    under vehicle.orig. Votes and links still use the vehicle's number, which is what the
    floor votes on."""
    out = dict(vehicle)
    orig = out.pop("orig", None) or {}
    for k in ("sponsor", "cosponsors", "cosnames", "area", "introduced"):
        if carried.get(k) is not None:
            out[k] = carried[k]
        else:
            out.pop(k, None)
    out["title"] = carried.get("title") or label or out.get("title", "")
    orig.update(num=vehicle.get("num"), url=vehicle.get("url"), introduced=vehicle.get("introduced"))
    out["vehicle"] = {"orig": orig, "url": carried.get("url")}
    return out


def read_bill(bid: str, vehicles: dict) -> dict:
    """One bill by its id. A vehicle is shown as the bill it carries: both downloads must work."""
    c, t, n = BILL_ID.match(bid).groups()
    ve = vehicles.get(bid)
    if not ve:
        return fetch_bill(int(c), t, int(n))
    cm = BILL_ID.match(ve["carries"])
    return carry(fetch_bill(int(c), t, int(n), swap=ve["since"]), fetch_bill(int(cm.group(1)), cm.group(2), int(cm.group(3))), ve.get("label") or "")


def keep_vehicle(new: dict, old: dict | None) -> dict:
    """vehicle_note's fields plus what the last download added (the old identity, the carried bill's link)."""
    old = old or {}
    return {**new, **{k: old[k] for k in ("orig", "url") if old.get(k)}}


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


# ---------------------------------------------------------------- when a Congress ends
# The first refresh after noon Eastern on Jan 3 moves the old Congress to site/data/archive/<n>.json
# (with <n>-rollcalls.json and <n>-cosponsors.json) and starts the new one empty, because bill and
# roll call numbers start over. Bills already sent to the President can still be signed after that
# and law numbers come weeks later, so the archive keeps updating until those are settled.
CLOSE_PER_RUN = 60        # archived bills re-read per run
CLOSE_BUDGET_S = 150
CLOSE_BY = "04-01"        # anything still open by then stays as it is


def archives() -> list[int]:
    return sorted((int(p.stem) for p in ARCHIVE.glob("*.json") if p.stem.isdigit()), reverse=True)


def start_new_congress(prev: dict, tracked: dict, congress: int) -> tuple[dict, dict]:
    """Archive the Congress in `prev` and return an empty ledger and tracking state for the new one."""
    old = prev["congress"]
    f = ARCHIVE / f"{old}.json"
    if not f.exists():  # never overwrite one
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        bills = [{k: v for k, v in b.items() if k != "reference"} for b in prev.get("bills") or [] if b.get("congress") == old]
        f.write_text(json.dumps({"congress": old, "ended": first_day_of(old + 1), "generatedAt": prev.get("generatedAt"), "bills": bills,
                                 "votes": prev.get("votes") or {}}, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        for src in (ROLLCALLS, COSPONSORS):
            if src.exists():
                (ARCHIVE / f"{old}-{src.name}").write_bytes(src.read_bytes())
        print(f"archived the {ordinal(old)} Congress: {len(bills)} bills")
    ROLLCALLS.write_text(json.dumps({"congress": congress, "src": "Voteview (UCLA), voteview.com", "members": {}, "votes": []}) + "\n", encoding="utf-8")
    COSPONSORS.write_text("{}\n", encoding="utf-8")
    keep = {k: tracked[k] for k in ("rule", "schema", "statusRule", "outcomeRule", "passRule", "down") if k in tracked}
    left = [b for b in (tracked.get("backfill") or {}).get("queue") or [] if b.startswith(f"{old}-")]
    return ({"congress": congress, "bills": [], "votes": {"senate": [], "house": []}, "generatedAt": prev.get("generatedAt"), "outage": prev.get("outage")},
            {**keep, "bills": [], "lastDiscovery": f"{first_day_of(congress)}T17:00:00+00:00", "closing": {"congress": old, "queue": left, "read": {}}})


def unsettled(b: dict) -> bool:
    """Sent to the President with no decision yet, or signed without a law number."""
    if b.get("status") == "law":
        return not re.search(r"\d", b.get("law") or "")
    return b.get("status") == "passed2" and (b.get("reached") or 0) >= 5


def finish_last_congress(tracked: dict, now: dt.datetime, curated: dict, vehicles: dict, clock=time.monotonic) -> None:
    """Re-read the archived bills that could still change, each about once a day. Runs after this
    Congress's own work and never touches it; a failed read leaves the archived copy alone."""
    cl = tracked["closing"]
    f = ARCHIVE / f"{cl['congress']}.json"
    arch = load_json(f, None)
    queue, read = set(cl.get("queue") or []), cl.setdefault("read", {})
    todo = [b for b in (arch or {}).get("bills") or [] if unsettled(b) or b["id"] in queue]
    if not todo or now.date().isoformat() >= f"{first_day_of(cl['congress'] + 1)[:4]}-{CLOSE_BY}":
        tracked.pop("closing")
        print(f"the {ordinal(cl['congress'])} Congress's archive is final ({len(todo)} bills never settled)")
        return
    day_ago = (now - dt.timedelta(hours=20)).isoformat(timespec="seconds")
    due = sorted((b for b in todo if read.get(b["id"], "") < day_ago), key=lambda b: (read.get(b["id"], ""), b.get("status") == "law"))[:CLOSE_PER_RUN]  # undecided ones first
    start, fails, changed = clock(), 0, 0
    for b in due:
        if fails >= BREAKER_LIMIT or clock() - start > CLOSE_BUDGET_S:
            break
        bid = b["id"]
        try:
            fresh = read_bill(bid, vehicles)
        except Exception as e:  # noqa: BLE001
            fails += 1
            warn(f"archive {bid}: {e}")
            continue
        fails = 0
        read[bid] = now.isoformat(timespec="seconds")
        queue.discard(bid)
        for k in ("cosnames", "strong", "recorded"):
            fresh.pop(k, None)
        new = merge(fresh, curated.get(bid))
        new.pop("reference", None)
        new.update(id=bid, **{k: b[k] for k in ("fetched", "sum") if b.get(k)})
        if bid in vehicles:
            v, new.setdefault("fns", {})["veh"] = vehicle_note(vehicles[bid])
            new["vehicle"] = keep_vehicle(v, new.get("vehicle"))
        if new != b:
            b.clear()
            b.update(new)
            changed += 1
    cl["queue"] = sorted(queue)
    if changed:
        arch["generatedAt"] = now.isoformat(timespec="seconds")
        f.write_text(json.dumps(arch, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"archive {cl['congress']}: {len(todo)} bills not settled, {len(due)} due, {changed} changed")


def main() -> int:
    mode = os.environ.get("MODE", "auto").lower()
    now = dt.datetime.now(dt.timezone.utc)
    curated = load_json(CURATED, {"meta": {}, "bills": {}})
    vehicles = load_vehicles(load_json(VEHICLES, {}))
    meta = curated.get("meta") or {}
    prev = load_json(OUT, {})
    tracked = load_json(TRACKED, {"bills": [], "lastDiscovery": None})

    congress, session = congress_now(now)
    first_day = dt.datetime.fromisoformat(first_day_of(congress)).replace(tzinfo=dt.timezone.utc)
    rolled = bool(prev.get("congress")) and prev["congress"] < congress
    if rolled:
        prev, tracked = start_new_congress(prev, tracked, congress)
    # everything below is about this Congress only; finish_last_congress() gets the full lists
    every = {"bills": curated.get("bills") or {}, "vehicles": vehicles}
    curated = {**curated, "bills": {k: v for k, v in every["bills"].items() if k.startswith(f"{congress}-")}}
    vehicles = {k: v for k, v in vehicles.items() if k.startswith(f"{congress}-")}

    if mode in ("backfill", "backfill-dry"):
        raw = os.environ.get("BACKFILL_SINCE", "").strip()
        since = dt.datetime.fromisoformat(raw).replace(tzinfo=dt.timezone.utc) if raw else first_day
        items = list_updated(congress, since, cap=40000)
        if items is None:
            return 1
        picks = [i for i in items if is_candidate(i)]
        cats = {}
        for i in picks:
            t = ((i.get("latestAction") or {}).get("text") or "").lower()
            k = ("became law" if "public law" in t or "signed by" in t else
                 "vetoed" if "veto" in t else
                 "sent to president" if "presented to" in t else
                 "failed / cloture" if re.search(r"failed|cloture|not invoked", t) else
                 "passed one chamber, waiting on the other" if re.search(r"received in the|held at the desk", t) else
                 "passed or agreed to" if re.search(r"passed|agreed to", t) else "other floor action")
            cats[k] = cats.get(k, 0) + 1
        new = [x for x in (item_id(congress, i) for i in picks) if x and x not in tracked["bills"]]
        print(f"backfill since {since.date()}: {len(items)} bills listed, {len(picks)} candidates, {len(new)} not yet tracked")
        for k, v in sorted(cats.items(), key=lambda kv: -kv[1]):
            print(f"  {v:5}  {k}")
        print(f"  ~{len(new) * 3} API calls, about {-(-len(new) // BACKFILL_BATCH)} hourly batches of {BACKFILL_BATCH}")
        if mode == "backfill-dry":
            return 0
        q = tracked.setdefault("backfill", {"queue": []})
        q["queue"] = sorted(set(q.get("queue") or []) | set(new))
        q["since"], q["queued"] = since.date().isoformat(), now.isoformat(timespec="seconds")
        mode = "full"

    if tracked.get("schema", 1) == 2:
        q = tracked.setdefault("backfill", {"queue": []})
        q["queue"] = sorted(set(q.get("queue") or []) | set(tracked["bills"]))
        q["queued"], q["reason"] = now.isoformat(timespec="seconds"), "re-download for cosponsor names"
        q.pop("finished", None)
        tracked["schema"] = 3
        print(f"schema 3: queued {len(q['queue'])} bills to re-download for cosponsor names")
    if tracked.get("schema", 1) < 2:
        q = tracked.setdefault("backfill", {"queue": []})
        q["queue"] = sorted(set(q.get("queue") or []) | set(tracked["bills"]))
        q["queued"], q["reason"] = now.isoformat(timespec="seconds"), "re-download for cosponsor states"
        q.pop("finished", None)
        tracked["schema"] = 3
        print(f"schema 2: queued {len(q['queue'])} bills to re-download for cosponsor states")

    # Checked on every run, before the schedule decides what to update, so a rule
    # change starts its re-check right away, even during recess.
    if tracked.get("outcomeRule") != OUTCOME_RULE:
        done = [b["id"] for b in (prev.get("bills") or []) if b.get("status") in ("law", "vetoed") or b.get("law")]
        q = tracked.setdefault("backfill", {"queue": []})
        q["queue"] = sorted(set(q.get("queue") or []) | set(done))
        q.pop("finished", None)
        tracked["outcomeRule"] = OUTCOME_RULE
        print(f"outcome rule changed to {OUTCOME_RULE}: queued {len(done)} laws and vetoed bills to re-read")
    if tracked.get("passRule") != PASS_RULE:
        redo = [b["id"] for b in (prev.get("bills") or []) if needs_pass_reread(b)]
        if redo:
            q = tracked.setdefault("backfill", {"queue": []})
            q["queue"] = sorted(set(q.get("queue") or []) | set(redo))
            q.pop("finished", None)
        tracked["passRule"] = PASS_RULE
        print(f"passage rule changed to {PASS_RULE}: queued {len(redo)} bills to re-read")
    if tracked.get("statusRule") != STATUS_RULE:
        q = tracked.setdefault("backfill", {"queue": []})
        q["queue"] = sorted(set(q.get("queue") or []) | set(tracked["bills"]))
        q.pop("finished", None)
        tracked["statusRule"] = STATUS_RULE
        print(f"status rule changed to {STATUS_RULE}: queued {len(q['queue'])} bills to re-check")

    do_bills, do_votes = plan(mode, now, meta.get("calendar") or {}, tracked.get("lastDiscovery"), tracked.get("lastVotes"))
    if rolled:
        do_bills = do_votes = True
    queue = (tracked.get("backfill") or {}).get("queue") or []
    if queue:
        do_bills = True
    DOWN.clear()
    if tracked.get("congressDown"):  # older single-source state
        tracked.setdefault("down", {})["congress"] = tracked.pop("congressDown")
    if (tracked.get("down") or {}).get("congress") and mode == "auto":
        do_bills = True  # while Congress.gov is down, every run checks, so the site notices it's back
    down = None  # whether Congress.gov failed this run; None if this run didn't ask it
    print(f"mode={mode} bills={do_bills} votes={do_votes} backfill_queue={len(queue)}")
    auto_by_id = {b["id"]: b for b in prev.get("bills", []) if isinstance(b, dict) and b.get("id")}

    if do_bills:
        last = tracked.get("lastDiscovery")
        since = dt.datetime.fromisoformat(last) if last else now - dt.timedelta(days=2)
        since -= dt.timedelta(hours=1)
        items = list_updated(congress, since)
        updated = set()
        for it in items or []:
            bid = item_id(congress, it)
            if not bid:
                continue
            updated.add(bid)
            if is_candidate(it) and bid not in tracked["bills"]:
                tracked["bills"].append(bid)
        if items is not None:
            tracked["lastDiscovery"] = now.isoformat(timespec="seconds")

        # once a day: queue bills that had a roll call but weren't picked up yet
        last = tracked.get("voteDiscovery")
        try:
            due = not last or (now - dt.datetime.fromisoformat(last)).total_seconds() > 20 * 3600
        except ValueError:
            due = True
        if due:
            rc = rollcall_bills(congress)
            if rc is not None:
                tracked["voteDiscovery"] = now.isoformat(timespec="seconds")
                skip = set(tracked["bills"]) | set(tracked.get("dropped") or [])
                fresh = sorted(rc - skip - set(queue))
                if fresh:
                    q = tracked.setdefault("backfill", {"queue": []})
                    q["queue"] = queue = sorted(set(queue) | set(fresh))
                    q.pop("finished", None)
                print(f"roll call discovery: {len(rc)} bills with roll calls, {len(fresh)} new to check")

        # bills with a new roll call go to the front of the queue, even if dropped before
        try:
            fresh_rc = fresh_rollcall_bills(prev.get("votes") or {}, congress, tracked, queue)
        except Exception as e:  # noqa: BLE001
            fresh_rc = []
            warn(f"roll call re-check skipped ({e.__class__.__name__})")
        if fresh_rc:
            for bid in fresh_rc:
                if bid in (tracked.get("dropped") or []):
                    tracked["dropped"].remove(bid)
            q = tracked.setdefault("backfill", {"queue": []})
            q["queue"] = queue = fresh_rc + [b for b in queue if b not in fresh_rc]
            q.pop("finished", None)
            print(f"new roll calls: re-checking {', '.join(fresh_rc)}")

        # this run's slice of the backfill queue
        batch = queue[:BACKFILL_BATCH]
        for bid in batch:
            if bid not in tracked["bills"]:
                tracked["bills"].append(bid)
        if queue:
            tracked["backfill"]["queue"] = queue[BACKFILL_BATCH:]
            print(f"backfill: {len(batch)} this run, {len(queue) - len(batch)} left")
            if not tracked["backfill"]["queue"]:
                tracked["backfill"]["finished"] = now.isoformat(timespec="seconds")

        wanted = {}
        for bid, c in (curated.get("bills") or {}).items():
            try:
                wanted[bid] = (int(c["congress"]), c["type"].lower(), int(c["number"]))
            except (KeyError, ValueError, AttributeError):
                warn(f"curated bill {bid} is missing congress/type/number")
        for bid in tracked["bills"]:
            m = re.match(r"^(\d+)-([a-z]+)(\d+)$", bid)
            if m and bid not in wanted:
                wanted[bid] = (int(m.group(1)), m.group(2), int(m.group(3)))
        curated_ids = set((curated.get("bills") or {}).keys())
        # vehicles are always kept, whatever the keep rule says about how they passed
        for bid in vehicles:
            m = BILL_ID.match(bid)
            wanted.setdefault(bid, (int(m.group(1)), m.group(2), int(m.group(3))))
            if bid not in tracked["bills"]:
                tracked["bills"].append(bid)
            if bid in (tracked.get("dropped") or []):
                tracked["dropped"].remove(bid)

        # Only re-download what could have changed: curated bills, anything Congress.gov
        # updated since the last check, new or never-fetched bills, and a few of the
        # stalest as a safety net. Everything else keeps its last good data.
        def age(bid: str) -> float:
            f = (auto_by_id.get(bid) or {}).get("fetched")
            try:
                return (now - dt.datetime.fromisoformat(f)).total_seconds()
            except (TypeError, ValueError):
                return float("inf")
        stale = sorted((b for b in wanted if age(b) > 7 * 86400), key=age, reverse=True)[:STALE_PER_RUN]
        refetch = curated_ids | updated | set(stale) | set(batch) | {b for b in wanted if b not in auto_by_id}
        # vehicles every bill check: two bills, and what they carry can change under the same number
        refetch |= set(vehicles)
        # a bill just taken off the vehicle list still shows the bill it carried until it's read again
        refetch |= {bid for bid, x in auto_by_id.items() if bid in wanted and (x.get("vehicle") or {}).get("orig") and bid not in vehicles}
        if tracked.get("rule") != KEEP_RULE:
            if RULE_ONLY_WIDENS and tracked.get("rule"):
                again = tracked.pop("dropped", [])
                q = tracked.setdefault("backfill", {"queue": []})
                q["queue"] = sorted(set(q.get("queue") or []) | set(again))
                q.pop("finished", None)
                print(f"keep rule changed to {KEEP_RULE}: re-checking {len(again)} dropped bills")
            else:
                refetch |= set(wanted)
                print(f"keep rule changed to {KEEP_RULE}: re-checking every tracked bill")
            tracked["rule"] = KEEP_RULE
        print(f"bills: {len(wanted)} tracked, re-downloading {len(refetch & set(wanted))}")
        breaker = Breaker(BREAKER_LIMIT, BILL_BUDGET_MIN * 60)
        for bid, (c, t, n) in sorted(wanted.items()):
            if bid not in refetch:
                continue
            was_out = breaker.out_of_time
            if breaker.stop():
                if breaker.out_of_time and not was_out and not breaker.tripped:
                    warn(f"Congress.gov is slow; stopped bill downloads after {BILL_BUDGET_MIN} minutes, the rest wait for the next run")
                breaker.skipped.add(bid)
                continue
            try:
                fresh = read_bill(bid, vehicles)
            except Exception as e:  # noqa: BLE001
                warn(f"{bid}: {e}")
                if " API 404 " in str(e):  # Congress.gov answered: there's no such bill. Not an outage, and no retry
                    breaker.ok()
                    if bid not in auto_by_id and bid in tracked["bills"]:
                        tracked["bills"].remove(bid)
                    continue
                breaker.fail(bid)
                if breaker.tripped:
                    warn(f"Congress.gov isn't responding ({BREAKER_LIMIT} bills in a row failed); stopping bill downloads this run")
                continue
            breaker.ok()
            if bid not in curated_ids and bid not in vehicles and not fresh.get("strong"):
                # discovered but only committee-level activity: stop tracking
                auto_by_id.pop(bid, None)
                if bid in tracked["bills"]:
                    tracked["bills"].remove(bid)
                    d = tracked.setdefault("dropped", [])
                    if bid not in d:
                        d.append(bid)  # checked once and didn't qualify; roll call discovery skips it
                # a roll call newer than Congress.gov's record of the bill: Congress.gov hasn't posted
                # it yet, so look again next bill check instead of counting it as checked
                seen = tracked.get("rcSeen") or {}
                if seen.get(bid, "") > str((fresh.get("latest") or {}).get("actionDate") or "")[:10]:
                    del seen[bid]
                continue
            if bid in (tracked.get("dropped") or []):
                tracked["dropped"].remove(bid)  # it qualifies now (e.g. a later floor vote)
            fresh["id"] = bid
            fresh["fetched"] = now.isoformat(timespec="seconds")
            auto_by_id[bid] = fresh
        # bills that failed or never ran go back on the queue, backfill or not: the listing's
        # "updated since" mark has already moved past them, so nothing else would retry them.
        # After an outage, pause the self-chaining for an hour (scheduled runs still pick it up)
        back = requeue(sorted(refetch & set(wanted)), breaker)
        if back:
            q = tracked.setdefault("backfill", {"queue": []})
            q["queue"] = sorted(set(q.get("queue") or []) | set(back))
            q.pop("finished", None)
            print(f"backfill: {len(back)} bills back on the queue")
        down = items is None or breaker.struggling
        if breaker.struggling:
            tracked.setdefault("backfill", {"queue": []})["pausedUntil"] = (now + dt.timedelta(hours=1)).isoformat(timespec="seconds")
        else:
            (tracked.get("backfill") or {}).pop("pausedUntil", None)

    bills = []
    ids = set(auto_by_id) | set((curated.get("bills") or {}).keys())
    for bid in sorted(ids):
        cur = (curated.get("bills") or {}).get(bid)
        auto = auto_by_id.get(bid)
        if not cur and bid not in tracked["bills"]:
            continue
        if auto and auto.get("auto") is not None:
            auto = {k: v for k, v in auto.items() if k not in ("auto",)}
        if auto:
            auto.pop("strong", None)
            auto.pop("recorded", None)
        b = merge(auto, cur)
        b["id"] = bid
        if b.get("status") == "passed1" and (b.get("reached") or 0) >= 4:
            b["status"] = "passed2"  # saved before this status existed
        if bid in vehicles:
            v, b.setdefault("fns", {})["veh"] = vehicle_note(vehicles[bid])
            b["vehicle"] = keep_vehicle(v, b.get("vehicle"))
        if b.get("congress") and b.get("congress") < congress and not b.get("reference") and b.get("auto"):
            b["reference"] = True
        bills.append(b)

    votes = prev.get("votes") or {"senate": [], "house": []}
    if do_votes:
        votes = {"senate": senate_with_backoff(congress, session, now, tracked, votes.get("senate") or []),
                 "house": house_with_fallback(congress, session, now, tracked, votes.get("house") or [])}
        tracked["lastVotes"] = now.isoformat(timespec="seconds")

    # what each bill does (CRS); runs only alongside a bill check, never when Congress.gov is down
    summaries = load_json(SUMMARIES, {})
    if do_bills and not DOWN.get("congress"):
        try:
            if refresh_summaries(bills, summaries, now.astimezone(CT).date().isoformat()):
                SUMMARIES.write_text(json.dumps(summaries, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            warn(f"bill summaries skipped ({e.__class__.__name__})")
    # cosponsor names go in their own file so the main ledger stays small; a bill that
    # wasn't re-downloaded this run keeps the names from last time
    try:
        if split_cosponsors(bills, COSPONSORS):
            print(f"cosponsor names updated ({COSPONSORS.name})")
    except Exception as e:  # noqa: BLE001
        for b in bills:
            b.pop("cosnames", None)
        warn(f"cosponsor names skipped ({e.__class__.__name__})")
    for b in bills:
        s = summaries.get(b["id"]) or {}
        if s.get("t"):
            b["sum"] = {"t": s["t"], "d": s.get("d", ""), "v": s.get("v", "")}

    # what's coming to the floor; each part keeps its last good copy if anything goes wrong
    floor = dict(prev.get("floor") or {})
    if do_bills or do_votes:
        try:
            floor["house"] = house_floor(now, congress, floor.get("house"), house_days=session_days((meta.get("calendar") or {}).get("house")))
        except Exception as e:  # noqa: BLE001
            warn(f"House floor schedule skipped ({e.__class__.__name__})")
    try:
        cal = meta.get("calendar") or {}
        floor["senate"] = senate_cloture_ahead(bills, session_days(cal.get("senate")), now.astimezone(CT).date())
    except Exception as e:  # noqa: BLE001
        warn(f"Senate cloture schedule skipped ({e.__class__.__name__})")
    if not floor.get("house"):
        floor.pop("house", None)

    if tracked.get("closing") and do_bills and not down:
        try:
            finish_last_congress(tracked, now, every["bills"], every["vehicles"])
        except Exception as e:  # noqa: BLE001
            warn(f"last Congress's archive skipped ({e.__class__.__name__})")

    if down is not None:
        DOWN["congress"] = down
    since, shown = outages(tracked.get("down") or {}, shown_outages(prev.get("outage")), DOWN, now)
    if since:
        tracked["down"] = since
    else:
        tracked.pop("down", None)
    outage = {"since": min(shown.values()), "sources": shown} if shown else None

    ledger = {
        "generatedAt": now.isoformat(timespec="seconds") if (do_bills or do_votes) else prev.get("generatedAt") or now.isoformat(timespec="seconds"),
        "congress": congress, "session": session,
        "meta": meta, "bills": bills, "votes": votes, "floor": floor,
        "warnings": WARN[-20:],
    }
    if archives():
        ledger["archives"] = archives()
    if outage:
        ledger["outage"] = outage
    OUT.parent.mkdir(parents=True, exist_ok=True)
    new = json.dumps(ledger, indent=1, ensure_ascii=False, sort_keys=True)
    old = OUT.read_text(encoding="utf-8") if OUT.exists() else ""

    if data_changed(new, old):
        OUT.write_text(new + "\n", encoding="utf-8")
        print(f"wrote {OUT.relative_to(ROOT)}: {len(bills)} bills, {len(votes.get('senate', []))} Senate and {len(votes.get('house', []))} House votes")
    else:
        print("no data changes")
    if do_bills or do_votes:
        TRACKED.write_text(json.dumps(tracked, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
