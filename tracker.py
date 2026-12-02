# -*- coding: utf-8 -*-
"""Liquipedia tracker: Arab teams and players in S-Tier and A-Tier tournaments.

Sends ready Arabic Discord embeds for:
  * participation  - an Arab team (or a team with an Arab player) appears in the
                     participants list of a tournament (qualified or invited)
  * match results  - every finished match of a tracked team
  * placements     - the place and prize a tracked team gets in the prize pool

Data comes only from the official Liquipedia MediaWiki API (wikitext through
action=query, 1 request every 2+ seconds; the prize pool through action=parse,
at most one parse every 30 seconds).
"""

import gzip
import html
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import sources as S

LQ_UA = "ArabEsportsNewsBot/1.0 (GitHub Actions; Discord news feed)"
API = "https://liquipedia.net/%s/api.php"
ARAB_FLAGS = {"sa", "ae", "eg", "jo", "kw", "qa", "bh", "om", "iq", "lb", "sy", "ps",
              "ma", "dz", "tn", "ly", "sd", "ye", "mr"}
DEMONYMS = ["Saudi Arabian", "Emirati", "Egyptian", "Jordanian", "Kuwaiti", "Qatari",
            "Bahraini", "Omani", "Iraqi", "Lebanese", "Syrian", "Palestinian", "Moroccan",
            "Algerian", "Tunisian", "Libyan", "Sudanese", "Yemeni", "Mauritanian"]
FLAG_AR = {"sa": "السعودية", "ae": "الإمارات", "eg": "مصر", "jo": "الأردن", "kw": "الكويت",
           "qa": "قطر", "bh": "البحرين", "om": "عمان", "iq": "العراق", "lb": "لبنان",
           "sy": "سوريا", "ps": "فلسطين", "ma": "المغرب", "dz": "الجزائر", "tn": "تونس",
           "ly": "ليبيا", "sd": "السودان", "ye": "اليمن", "mr": "موريتانيا"}
MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس",
             "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
TZ = {"UTC": 0, "GMT": 0, "SGT": 8, "CST": 8, "KST": 9, "JST": 9, "CET": 1, "CEST": 2,
      "EET": 2, "EEST": 3, "MSK": 3, "AST": 3, "GST": 4, "IST": 5.5, "WIB": 7, "PHT": 8,
      "BST": 1, "WET": 0, "WEST": 1, "EST": -5, "EDT": -4, "CDT": -5, "MST": -7, "MDT": -6,
      "PST": -8, "PDT": -7, "BRT": -3, "ART": -3, "AEST": 10, "AEDT": 11, "TRT": 3}

HOT_EXTRA = 5            # rotating wikis per run besides the ones with live Arab events
PLAYERS_PER_RUN = 1      # wikis whose Arab player lists are refreshed per run
PRIZE_EVERY = 90 * 60    # seconds between prize pool checks of one tournament
MAX_PARSE = 3            # action=parse calls per run
RESULT_MAX_AGE = 3 * 86400

COLORS = {"part": 0x32C9E5, "win": 0x2ECC71, "loss": 0xE74C3C, "draw": 0x95A5A6,
          "place": 0xF8E71C}

_last = [0.0]


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ API
def api(wiki, params, parse=False):
    """GET the Liquipedia API with the required pauses. Returns JSON or None."""
    gap = 31 if parse else 2.5
    wait = _last[0] + gap - time.time()
    if wait > 0:
        time.sleep(wait)
    url = API % wiki + "?" + "&".join("%s=%s" % (k, quote(str(v), safe="|:/")) for k, v in params.items())
    url += "&format=json"
    for attempt in range(2):
        _last[0] = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": LQ_UA, "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0 and not parse:
                time.sleep(20)
                continue
            log("  ! liquipedia", wiki, e.code, params.get("action"), str(params.get("titles") or params.get("page") or "")[:60])
            return None
        except Exception as e:  # noqa
            log("  ! liquipedia", wiki, type(e).__name__, str(e)[:80])
            return None
    return None


def pages_text(wiki, titles):
    """{requested title: wikitext} for up to 50 titles, following redirects."""
    out = {}
    for i in range(0, len(titles), 40):
        chunk = titles[i:i + 40]
        d = api(wiki, {"action": "query", "prop": "revisions", "rvprop": "content",
                       "rvslots": "main", "redirects": 1, "titles": "|".join(chunk)})
        if not d:
            continue
        q = d.get("query", {})
        back = {}
        for m in q.get("normalized", []) + q.get("redirects", []):
            back[m["to"]] = back.get(m["from"], m["from"])
        for p in q.get("pages", {}).values():
            if "revisions" in p:
                t = p["title"]
                out[back.get(t, t)] = p["revisions"][0]["slots"]["main"].get("*", "")
                out[t] = out[back.get(t, t)]
    return out


# ------------------------------------------------------------------ wikitext
def strip_comments(t):
    return re.sub(r"<!--.*?-->", "", t, flags=re.S)


def templates(text, names):
    """Bodies of every {{Name ...}} (balanced) whose name is in names (lowercase)."""
    out, i = [], 0
    while True:
        i = text.find("{{", i)
        if i < 0:
            return out
        m = re.match(r"\{\{\s*([^|{}\n]+?)\s*(\||\}\})", text[i:])
        depth, j = 0, i
        while j < len(text):
            if text.startswith("{{", j):
                depth += 1; j += 2
            elif text.startswith("}}", j):
                depth -= 1; j += 2
                if depth == 0:
                    break
            else:
                j += 1
        if m and m.group(1).strip().lower() in names:
            out.append(text[i + 2:j - 2])
            i += 2
        else:
            i += 2
        if depth:
            return out


def parts(body):
    res, depth, cur, i = [], 0, "", 0
    while i < len(body):
        two = body[i:i + 2]
        if two in ("{{", "[["):
            depth += 1; cur += two; i += 2; continue
        if two in ("}}", "]]"):
            depth -= 1; cur += two; i += 2; continue
        if body[i] == "|" and depth == 0:
            res.append(cur); cur = ""
        else:
            cur += body[i]
        i += 1
    res.append(cur)
    return res


def params(body):
    """(name, positional list, named dict) of a template body."""
    ps = parts(body)
    pos, named = [], {}
    for p in ps[1:]:
        if re.match(r"\s*[\w ]+\s*=", p):
            k, v = p.split("=", 1)
            named[k.strip().lower()] = v.strip()
        else:
            pos.append(p.strip())
    return ps[0].strip(), pos, named


def plain(v):
    v = re.sub(r"\{\{[^{}]*\}\}", "", v or "")
    v = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", v)
    v = re.sub(r"\[https?://\S+ ([^\]]*)\]", r"\1", v)
    v = re.sub(r"<[^>]+>|'''?", "", v)
    return re.sub(r"\s+", " ", v).strip()


def section(text, *heads):
    """Text of the first level-2 section whose heading contains one of heads."""
    for h in heads:
        m = re.search(r"^==\s*[^=\n]*%s[^=\n]*==\s*$" % re.escape(h), text, re.M | re.I)
        if m:
            n = re.search(r"^==[^=].*?==\s*$", text[m.end():], re.M)
            return text[m.end(): m.end() + n.start()] if n else text[m.end():]
    return ""


def tier_of(v):
    v = (v or "").lower()
    if v in ("1", "s-tier", "s", "tier 1", "premier"):
        return "S-Tier"
    if v in ("2", "a-tier", "a", "tier 2", "major"):
        return "A-Tier"
    return None


# ------------------------------------------------------------------ tournaments
def tournament_list(text):
    out, sec = [], ""
    for line in strip_comments(text).splitlines():
        m = re.match(r"\*\s*([A-Za-z ]+)\s*$", line)
        if m:
            sec = m.group(1).strip().lower()
            continue
        m = re.match(r"\*\*\s*([^|]+)\|([^|]*)", line)
        if m and sec in ("upcoming", "ongoing", "concluded"):
            out.append((sec, m.group(1).strip().replace("_", " "), m.group(2).strip()))
    return out


def infobox(text):
    for b in templates(text, {"infobox league", "infobox tournament", "infobox series"}):
        return params(b)[2]
    return {}


def participants(text):
    """[{name, players:[(page title, flag)], flag, qual}] from the participants section."""
    sec = section(text, "Participants") or text
    sec = strip_comments(sec)
    out = []
    for b in templates(sec, {"opponent", "teamcard", "team card"}):
        name, pos, nm = params(b)
        team = nm.get("team") or nm.get("1") or (pos[0] if pos else "")
        players = []
        for pb in templates(b, {"person", "player"}):
            _, ppos, pnm = params(pb)
            pn = pnm.get("link") or (ppos[0] if ppos else pnm.get("1", ""))
            if pn and pnm.get("role", "").lower() not in ("coach", "analyst", "manager"):
                players.append((plain(pn), pnm.get("flag", "").lower()))
        for k in range(1, 11):
            pn = nm.get("p%d" % k)
            if pn:
                players.append((plain(nm.get("p%dlink" % k) or pn), nm.get("p%dflag" % k, "").lower()))
        team = plain(team)
        if not team and len(players) == 1:
            team = players[0][0]
        if not team or team.lower() in ("tbd", "tba", "bye"):
            continue
        qual = plain(nm.get("qualification") or nm.get("qualifier") or "")
        out.append({"name": team, "players": players, "flag": nm.get("flag", "").lower(), "qual": qual})
    return out


def arab_entries(parts_, arab_players):
    """{team: [arab player names]} - an empty list means the team itself is Arab."""
    team_re = re.compile(r"^(?:%s)\b" % "|".join(re.escape(t) for t in S.ARAB_TEAMS), re.I)
    out = {}
    for p in parts_:
        if team_re.search(p["name"]) or p["flag"] in ARAB_FLAGS:
            out[p["name"]] = []
            continue
        arabs = [short(n) for n, f in p["players"] if f in ARAB_FLAGS or n.lower() in arab_players]
        if arabs and len(arabs) * 2 >= len(p["players"]) >= 2:
            out[p["name"]] = []          # mostly Arab roster: an Arab team
        elif arabs:
            out[p["name"]] = arabs
    return out


# ------------------------------------------------------------------ matches
def initials(n):
    return "".join(w[0] for w in re.findall(r"[A-Za-z0-9]+", n)).lower()


def abbr(k, words):
    """True if k is built from a prefix of every word in order (navi = NAtus VIncere)."""
    if not words:
        return not k
    w = words[0]
    for n in range(min(len(w), len(k)), 0, -1):
        if w[:n] == k[:n] and abbr(k[n:], words[1:]):
            return True
    return False


def short(n):
    return re.sub(r"\s*\([^)]*\)$", "", n).strip()


def money(v):
    v = (v or "").strip()
    return "{:,}".format(int(v)) if v.isdigit() else v


def resolve(key, names):
    k = plain(key).lower().strip()
    if not k:
        return ""
    low = {n.lower(): n for n in names}
    for test in (lambda nl: nl == k,
                 lambda nl: re.sub(r"^team |^the | esports$| gaming$| esport$", "", nl) == k,
                 lambda nl: initials(nl) == k,
                 lambda nl: len(k) > 1 and abbr(k, re.findall(r"[a-z0-9]+", nl)),
                 lambda nl: k in nl.split(),
                 lambda nl: nl.startswith(k)):
        hit = [low[nl] for nl in low if test(nl)]
        if len(hit) == 1:
            return hit[0]
    return plain(key)


def opponent(v):
    """Display key of an opponent value like {{TeamOpponent|falcons|score=2}}."""
    for b in templates(v, {"teamopponent", "soloopponent", "opponent", "literalopponent",
                           "duoopponent", "team", "player"}):
        _, pos, nm = params(b)
        key = nm.get("template") or nm.get("1") or nm.get("p1") or (pos[0] if pos else "")
        score = nm.get("score")
        return plain(key), (int(score) if score and score.lstrip("-").isdigit() else None)
    return plain(v), None


def map_score(nm):
    s = {}
    for side in ("1", "2"):
        v = nm.get("score" + side)
        if v and v.isdigit():
            s[side] = int(v)
        else:
            vals = [int(x) for k, x in nm.items()
                    if re.match(r"t%s(?!firstside)[a-z0-9]+$" % side, k) and x.isdigit()]
            s[side] = sum(vals) if vals else None
    return s["1"], s["2"]


def parse_date(v):
    v = plain(re.sub(r"\{\{\s*Abbr/([A-Z]+)\s*\}\}", r" \1", v or ""))
    m = re.match(r"([A-Za-z]+ \d{1,2}, \d{4})(?: - (\d{1,2}:\d{2}))?\s*([A-Z]{2,5})?", v)
    if not m:
        m2 = re.match(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}:\d{2}))?", v)
        if not m2:
            return None
        d = datetime.strptime(m2.group(1) + " " + (m2.group(2) or "12:00"), "%Y-%m-%d %H:%M")
        return d.replace(tzinfo=timezone.utc)
    try:
        d = datetime.strptime(m.group(1) + " " + (m.group(2) or "12:00"), "%B %d, %Y %H:%M")
    except ValueError:
        return None
    off = TZ.get(m.group(3) or "UTC", 0)
    return (d - timedelta(hours=off)).replace(tzinfo=timezone.utc)


def matches(text):
    """Finished matches on a page: dicts with o1, o2, s1, s2, maps, date, section."""
    text = strip_comments(text)
    out = []
    for blk in templates(text, {"match", "match2"}):
        _, _, nm = params(blk)
        if "opponent1" not in nm:
            continue
        o1, sc1 = opponent(nm.get("opponent1", ""))
        o2, sc2 = opponent(nm.get("opponent2", ""))
        maps, w1, w2 = [], 0, 0
        for k in range(1, 10):
            mv = nm.get("map%d" % k)
            if not mv:
                continue
            for mb in templates(mv, {"map"}):
                _, _, mn = params(mb)
                a, b = map_score(mn)
                win = mn.get("winner")
                if win not in ("1", "2"):
                    if a is None or b is None or a == b:
                        continue          # map not played
                    win = "1" if a > b else "2"
                if win == "1":
                    w1 += 1
                else:
                    w2 += 1
                label = plain(mn.get("map", "")) or "Map %d" % k
                maps.append("%s %s-%s" % (label, a if a is not None else "", b if b is not None else "")
                            if a is not None else label)
        finished = nm.get("finished", "").lower() in ("true", "1", "yes") or nm.get("winner") in ("1", "2")
        if not finished:
            continue
        s1 = sc1 if sc1 is not None else w1
        s2 = sc2 if sc2 is not None else w2
        win = nm.get("winner")
        if win not in ("1", "2", "0"):
            win = "1" if s1 > s2 else "2" if s2 > s1 else "0"
        if nm.get("walkover") in ("1", "2"):
            win = nm["walkover"]
        out.append({"o1": o1, "o2": o2, "s1": s1, "s2": s2, "win": win, "maps": maps,
                    "date": parse_date(nm.get("date", "")), "bestof": nm.get("bestof", "")})
    return out


# ------------------------------------------------------------------ prize pool
def prize_places(wiki, page):
    """[(place, name, prize)] from the rendered prize pool table, or None."""
    d = api(wiki, {"action": "parse", "page": page, "prop": "text"}, parse=True)
    if not d or "parse" not in d:
        return None
    h = d["parse"]["text"]["*"]
    out, place = [], None
    for row in re.findall(r'<tr class="table2(?:&#95;|_){2}row--body[^"]*">(.*?)</tr>', h, re.S):
        m = re.search(r'prizepooltable-place[^>]*>\s*<span[^>]*>([^<]+)</span>', row)
        if m:
            place = m.group(1).strip()
        names = re.findall(r'<span class="name"[^>]*>\s*(?:<a [^>]*title="([^"]+)")?([^<]*)', row)
        prize = re.search(r'data-align="right"[^>]*>\s*([$€£][\d,.]+)', row)
        for t, txt in names:
            n = html.unescape(t or txt).strip()
            if n and place:
                out.append((place, n, prize.group(1) if prize else ""))
    return out


# ------------------------------------------------------------------ messages
def ar_date(s):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s or "")
    if not m:
        return ""
    return "%d %s %s" % (int(m.group(3)), MONTHS_AR[int(m.group(2)) - 1], m.group(1))


def lq_url(wiki, page):
    return "https://liquipedia.net/%s/%s" % (wiki, quote(page.replace(" ", "_"), safe="/:()'"))


def embed(title, url, desc, color, fields, ts=None):
    e = {"title": title[:250], "url": url, "description": desc[:3500], "color": color,
         "fields": [f for f in fields if f["value"]][:10],
         "footer": {"text": "المصدر: Liquipedia"}}
    if ts:
        e["timestamp"] = ts.astimezone(timezone.utc).isoformat()
    return e


def participation_embed(t, team, players, info):
    tname = t["name"]
    dates = ar_date(t["sdate"])
    if t["edate"] and t["edate"] != t["sdate"]:
        dates += " - " + ar_date(t["edate"])
    place = "، ".join(x for x in (t.get("city"), t.get("country")) if x)
    if t.get("type"):
        kind = {"offline": "حضوري", "online": "أونلاين"}.get(t["type"].lower(), t["type"])
        place = (place + " (" + kind + ")") if place else kind
    if players:
        title = "🎮 %s مع %s في %s" % ("، ".join(players), team, tname)
        desc = "يشارك اللاعب العربي %s مع فريق %s في بطولة %s." % ("، ".join(players), team, tname)
    else:
        title = "🏆 %s يشارك في %s" % (team, tname)
        desc = "أُضيف فريق %s إلى قائمة المشاركين في بطولة %s." % (team, tname)
    return embed(title, lq_url(t["wiki"], t["page"]), desc, COLORS["part"], [
        {"name": "اللعبة", "value": t["game"], "inline": True},
        {"name": "المستوى", "value": t["tier"], "inline": True},
        {"name": "الموعد", "value": dates, "inline": True},
        {"name": "المكان", "value": place, "inline": True},
        {"name": "الجوائز", "value": ("$" + money(t["prize"]).lstrip("$")) if t.get("prize") else "", "inline": True},
        {"name": "طريقة الوصول", "value": info.get("qual", "")[:200], "inline": True},
        {"name": "التشكيلة", "value": "، ".join(short(n) for n, _ in info.get("players", [])[:8]), "inline": False},
    ])


def result_embed(t, team, players, m, side, stage):
    other = m["o2"] if side == "1" else m["o1"]
    mine, theirs = (m["s1"], m["s2"]) if side == "1" else (m["s2"], m["s1"])
    if m["win"] == side:
        title, color = "✅ فوز %s على %s %d-%d" % (team, other, mine, theirs), COLORS["win"]
    elif m["win"] == "0":
        title, color = "➖ تعادل %s مع %s %d-%d" % (team, other, mine, theirs), COLORS["draw"]
    else:
        title, color = "❌ خسارة %s أمام %s %d-%d" % (team, other, mine, theirs), COLORS["loss"]
    maps = m["maps"]
    if side == "2":
        maps = [re.sub(r"(\d*)-(\d*)$", lambda x: "%s-%s" % (x.group(2), x.group(1)), s) for s in maps]
    desc = "%s | %s" % (t["name"], stage) if stage else t["name"]
    if players:
        desc += "\nاللاعب العربي: %s" % "، ".join(players)
    return embed(title, lq_url(t["wiki"], t["page"]), desc, color, [
        {"name": "اللعبة", "value": t["game"], "inline": True},
        {"name": "المستوى", "value": t["tier"], "inline": True},
        {"name": "الخرائط", "value": " · ".join(maps)[:1000], "inline": False},
    ], m["date"])


def place_embed(t, team, players, place, prize, final):
    p = place.replace("–", "-")
    if p == "1":
        title = "🥇 %s بطل %s" % (team, t["name"])
    elif p == "2":
        title = "🥈 %s وصيف %s" % (team, t["name"])
    elif p.startswith("3"):
        title = "🥉 %s في المركز %s في %s" % (team, p, t["name"])
    else:
        title = "📊 %s ينهي %s في المركز %s" % (team, t["name"], p)
    desc = "اللاعب العربي: %s" % "، ".join(players) if players else ""
    return embed(title, lq_url(t["wiki"], t["page"]), desc, COLORS["place"], [
        {"name": "اللعبة", "value": t["game"], "inline": True},
        {"name": "المستوى", "value": t["tier"], "inline": True},
        {"name": "الجائزة", "value": prize, "inline": True},
    ])


# ------------------------------------------------------------------ run
def refresh_players(st, wiki):
    names = set()
    for dem in DEMONYMS:
        d = api(wiki, {"action": "query", "list": "categorymembers", "cmnamespace": 0,
                       "cmtitle": "Category:%s Players" % dem, "cmlimit": 500})
        if d is None:
            return
        for m in d.get("query", {}).get("categorymembers", []):
            names.add(m["title"].lower())
    st["players"][wiki] = sorted(names)
    st["players_at"][wiki] = time.time()
    log("  Liquipedia %s: %d Arab players known" % (wiki, len(names)))


def run(st_all, send, max_posts=25):
    """send(embed) -> bool. Returns number of posts."""
    st = st_all.setdefault("lqt", {})
    st.setdefault("tourn", {})
    st.setdefault("idx", 0)
    st.setdefault("players", {})
    st.setdefault("players_at", {})
    st.setdefault("pidx", 0)
    wikis = dict(S.LIQUIPEDIA_WIKIS)
    order = [w for w, _ in S.LIQUIPEDIA_WIKIS]
    now = datetime.now(timezone.utc)
    posts = [0]

    def post(e, key, rec):
        if posts[0] >= max_posts:
            return False
        if send(e):
            posts[0] += 1
            rec.setdefault("sent", []).append(key)
            return True
        return False

    # Arab player lists: one wiki per run (all of them on the first runs that need them)
    missing = [w for w in order if w not in st["players"]]
    todo = missing[:2] if missing else [order[st["pidx"] % len(order)]]
    if not missing:
        st["pidx"] += PLAYERS_PER_RUN
    for w in todo:
        refresh_players(st, w)

    today = now.strftime("%Y-%m-%d")
    hot = sorted({r["wiki"] for r in st["tourn"].values() if r.get("arab") and r.get("status") != "done"
                  and (r.get("status") == "ongoing" or (r.get("sdate") or "9") <= today)})
    rot = [order[(st["idx"] + k) % len(order)] for k in range(len(order))]
    rot = [w for w in rot if w not in hot][:HOT_EXTRA]
    st["idx"] = (st["idx"] + HOT_EXTRA) % len(order)
    parses = [0]

    for wiki in hot + rot:
        game = wikis.get(wiki, wiki)
        lst = pages_text(wiki, ["Liquipedia:Tournaments"]).get("Liquipedia:Tournaments")
        if lst is None:
            continue
        seeded = wiki in st.setdefault("seeded", [])
        entries = tournament_list(lst)
        status_of = {p: s for s, p, _ in entries}
        texts = pages_text(wiki, [p for _, p, _ in entries])
        arab_pl = set(st["players"].get(wiki, []))
        for sec, page, lbl in entries:
            text = texts.get(page)
            key = wiki + ":" + page
            rec = st["tourn"].get(key)
            if text is None:
                continue
            ib = infobox(text)
            tier = tier_of(ib.get("liquipediatier"))
            if not tier:
                continue
            if rec is None:
                rec = st["tourn"][key] = {"wiki": wiki, "page": page, "sent": []}
            rec.update({"name": plain(ib.get("name")) or lbl, "game": game, "tier": tier,
                        "sdate": (ib.get("sdate") or ib.get("date") or "")[:10],
                        "edate": (ib.get("edate") or ib.get("date") or "")[:10],
                        "city": plain(ib.get("city")), "country": plain(ib.get("country")),
                        "type": plain(ib.get("type")),
                        "prize": plain(ib.get("prizepoolusd") or ib.get("prizepool")),
                        "status": rec.get("status") if rec.get("status") == "done" else sec,
                        "seen_at": time.time()})
            parts_ = participants(text)
            arab = arab_entries(parts_, arab_pl)
            info = {p["name"]: p for p in parts_}
            rec["arab"] = arab
            rec["names"] = [p["name"] for p in parts_]
            # 1) participation
            for team, players in arab.items():
                k = "part:" + team
                if k in rec["sent"]:
                    continue
                if sec == "concluded" or (not seeded and sec != "upcoming" and sec != "ongoing"):
                    rec["sent"].append(k)
                    continue
                post(participation_embed(rec, team, players, info.get(team, {})), k, rec)
        # 2) results and 3) placements for tournaments with Arab teams that are live
        for key, rec in list(st["tourn"].items()):
            if rec["wiki"] != wiki or not rec.get("arab") or rec.get("status") == "done":
                continue
            sec = status_of.get(rec["page"])
            if not seeded and sec == "concluded":
                rec["status"] = "done"        # finished before the bot first saw it
                continue
            started = rec.get("sdate") and rec["sdate"] <= now.strftime("%Y-%m-%d")
            if sec not in ("ongoing", "concluded") and not started:
                continue
            check_results(wiki, rec, now, post)
            if parses[0] < MAX_PARSE and time.time() - rec.get("pp_at", 0) > PRIZE_EVERY:
                parses[0] += 1
                check_places(wiki, rec, post, final=(sec == "concluded" or sec is None))
            if sec is None and rec.get("edate") and rec["edate"] < (now - timedelta(days=3)).strftime("%Y-%m-%d"):
                rec["status"] = "done"
        if not seeded:
            st["seeded"].append(wiki)
        log("  Liquipedia %s: %d tracked tournaments" % (
            wiki, sum(1 for r in st["tourn"].values() if r["wiki"] == wiki and r.get("arab"))))
    # forget old tournaments
    cut = time.time() - 60 * 86400
    st["tourn"] = {k: v for k, v in st["tourn"].items() if v.get("seen_at", 0) > cut}
    return posts[0]


def check_results(wiki, rec, now, post):
    d = api(wiki, {"action": "query", "list": "allpages", "apnamespace": 0,
                   "apprefix": rec["page"] + "/", "aplimit": 60})
    subs = [p["title"] for p in (d or {}).get("query", {}).get("allpages", [])]
    texts = pages_text(wiki, [rec["page"]] + subs[:39])
    first = not rec.get("matches_seeded")
    names = rec.get("names", [])
    team_re = re.compile(r"^(?:%s)\b" % "|".join(re.escape(t) for t in S.ARAB_TEAMS), re.I)
    for page, text in texts.items():
        if page != rec["page"] and not page.startswith(rec["page"] + "/"):
            continue
        stage = page[len(rec["page"]) + 1:] if page != rec["page"] else ""
        for m in matches(text):
            n1, n2 = resolve(m["o1"], names), resolve(m["o2"], names)
            for side, mine in (("1", n1), ("2", n2)):
                players = rec["arab"].get(mine)
                if players is None and team_re.search(mine):
                    players = []
                if players is None:
                    continue
                m2 = dict(m, o1=n1, o2=n2)
                k = "res:%s:%s:%s:%s" % (stage, n1, n2, m["date"].isoformat() if m["date"] else "")
                if k in rec["sent"]:
                    continue
                old = m["date"] and (now - m["date"]).total_seconds() > (6 * 3600 if first else RESULT_MAX_AGE)
                if (first and (old or not m["date"])) or old:
                    rec["sent"].append(k)
                    continue
                post(result_embed(rec, mine, players, m2, side, stage), k, rec)
    rec["matches_seeded"] = True


def check_places(wiki, rec, post, final):
    rows = prize_places(wiki, rec["page"])
    rec["pp_at"] = time.time()
    if rows is None:
        return
    for place, name, prize in rows:
        players = rec["arab"].get(name)
        if players is None:
            continue
        k = "place:%s:%s" % (name, place)
        if k in rec["sent"]:
            continue
        post(place_embed(rec, name, players, place, prize, final), k, rec)
