# -*- coding: utf-8 -*-
"""Arab esports news -> Discord.
Collects news (Arabic sites, English esports sites, Google News), keeps only
Arab esports stories (teams, orgs, players, federations, tournaments) using
free GitHub Models AI, writes an Arabic title + summary, drops duplicates,
and posts to a Discord webhook. Standard library only."""

import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

import sources as S
import tracker

WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
MODEL = os.environ.get("AI_MODEL", "openai/gpt-4.1-mini")
FALLBACK_MODEL = "openai/gpt-4o-mini"
AI_URL = "https://models.github.ai/inference/chat/completions"
DRY_RUN = os.environ.get("DRY_RUN") == "1"

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "seen.json")
MAX_AGE_HOURS = float(os.environ.get("MAX_AGE_HOURS", "24"))
FIRST_RUN_HOURS = float(os.environ.get("FIRST_RUN_HOURS", "6"))  # first run only posts recent items
BATCH_SIZE = 8                # items per AI request
MAX_AI_CALLS = 8              # per run (free tier ~150 requests/day)
MAX_POSTS = 30                # per run, the rest waits for the next run
KEEP_DAYS = 45                # Liquipedia rows are checked for 30 days
UA = "Mozilla/5.0 (compatible; ArabEsportsBot/1.0)"

ESPORTS_RE = re.compile("|".join(re.escape(w) for w in S.ESPORTS_WORDS), re.I)
ARAB_RE = re.compile(r"\b(?:%s)" % "|".join(re.escape(w) for w in S.ARAB_WORDS), re.I)
BLOCKED_RE = re.compile("|".join(re.escape(w) for w in S.BLOCKED_TITLE_WORDS) + r"|\b\d{1,2}–\d{1,2}\b[^|]{0,60}\|", re.I)  # also auto score pages (old matches re-dated by Google News)
ARABIC_CHARS = re.compile(r"[؀-ۿ]")


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ state
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"seen": {}, "titles": [], "recent": []}


def save_state(st):
    cutoff = time.time() - KEEP_DAYS * 86400
    st["seen"] = {k: v for k, v in st["seen"].items() if v > cutoff}
    st["titles"] = [t for t in st["titles"] if t[1] > cutoff][-3000:]
    st["recent"] = st["recent"][-60:]
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=0)


# ------------------------------------------------------------------ fetch
def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def clean(text, limit=500):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def parse_date(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(name, url, lang):
    try:
        root = ET.fromstring(http_get(url))
    except Exception as e:  # noqa
        log("  ! feed failed:", name, url[:90], type(e).__name__, str(e)[:80])
        return []
    items = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        f = {}
        for c in el:
            t = local(c.tag)
            if t == "link":
                f["link"] = (c.text or "").strip() or c.get("href", "")
            elif t == "source":
                f["publisher"] = (c.text or "").strip()
            elif t in ("title", "description", "summary", "pubDate", "published", "updated", "date"):
                f.setdefault(t, c.text or "")
            elif t == "encoded" and "description" not in f:
                f["description"] = c.text or ""
            elif t in ("thumbnail", "content") and c.get("url") and "image" not in f:
                f["image"] = c.get("url")
            elif t == "enclosure" and (c.get("type") or "").startswith("image"):
                f["image"] = c.get("url")
        title = clean(f.get("title"), 300)
        link = f.get("link", "").strip()
        if not title or not link:
            continue
        publisher = f.get("publisher") or name
        if name == "Google News" and " - " in title:
            t2, pub = title.rsplit(" - ", 1)
            title, publisher = t2.strip(), f.get("publisher") or pub.strip()
        desc = clean(f.get("description") or f.get("summary"), 600)
        if name == "Google News":
            desc = ""  # Google descriptions only repeat the title
        items.append({
            "title": title,
            "link": link,
            "desc": desc,
            "publisher": publisher,
            "feed": name,
            "lang": "ar" if ARABIC_CHARS.search(title) else lang if lang == "en" else "ar",
            "date": parse_date(f.get("pubDate") or f.get("published") or f.get("updated") or f.get("date")),
            "image": f.get("image"),
        })
    return items


# ------------------------------------------------------------------ Liquipedia
LQ_UA = "ArabEsportsNewsBot/1.0 (GitHub Actions; Discord news feed)"
LQ_PER_RUN = 6
ARAB_FLAGS = {"sa", "ae", "eg", "jo", "kw", "qa", "bh", "om", "iq", "lb", "sy", "ps",
              "ma", "dz", "tn", "ly", "sd", "ye", "mr"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
QUARTERS = ["1st", "2nd", "3rd", "4th"]


def lq_titles(now):
    out = []
    prev = (now.replace(day=1) - timedelta(days=1))
    for d in (now, prev):
        for base in ("Player Transfers", "Transfers"):
            out.append("%s/%d/%s" % (base, d.year, MONTHS[d.month - 1]))
            out.append("%s/%d/%s Quarter" % (base, d.year, QUARTERS[(d.month - 1) // 3]))
    return list(dict.fromkeys(out))


def lq_get(url):
    for attempt in range(3):
        req = urllib.request.Request(url, headers={"User-Agent": LQ_UA, "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    import gzip
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(15 * (attempt + 1))
                continue
            raise


def split_params(body):
    parts, depth, cur, i = [], 0, "", 0
    while i < len(body):
        two = body[i:i + 2]
        if two in ("{{", "[["):
            depth += 1; cur += two; i += 2; continue
        if two in ("}}", "]]"):
            depth -= 1; cur += two; i += 2; continue
        ch = body[i]
        if ch == "|" and depth == 0:
            parts.append(cur); cur = ""
        else:
            cur += ch
        i += 1
    parts.append(cur)
    out = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


def transfer_rows(text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    rows, i = [], 0
    while True:
        i = text.find("{{Transfer Row", i)
        if i < 0:
            return rows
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
        rows.append(split_params(text[i + len("{{Transfer Row"):j - 2]))
        i = j


def team_name(v):
    v = re.sub(r"\{\{[^}]*\}\}", "", v or "").strip()
    return v.title() if v else "None"


def liquipedia_transfers(wiki, game):
    from urllib.parse import quote
    now = datetime.now(timezone.utc)
    titles = "|".join(lq_titles(now))
    url = ("https://liquipedia.net/%s/api.php?action=query&prop=revisions&rvprop=content"
           "&rvslots=main&format=json&titles=%s" % (wiki, quote(titles)))
    try:
        data = lq_get(url)
    except Exception as e:  # noqa
        log("  ! liquipedia failed:", wiki, type(e).__name__, str(e)[:80])
        return None
    arab_t = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(t) for t in S.ARAB_TEAMS), re.I)
    items = []
    for page in data.get("query", {}).get("pages", {}).values():
        if "revisions" not in page:
            continue
        for r in transfer_rows(page["revisions"][0]["slots"]["main"].get("*", "")):
            players = []
            for n in [""] + [str(k) for k in range(2, 16)]:
                nm = r.get("name" + n)
                if nm:
                    players.append((nm, r.get("flag" + n, "").lower()))
            date = r.get("date", "")[:10]
            if not players or not re.match(r"\d{4}-\d{2}-\d{2}$", date):
                continue
            old_t, new_t = team_name(r.get("team1")), team_name(r.get("team2"))
            flags = {f for _, f in players}
            if not (flags & ARAB_FLAGS or arab_t.search(old_t + " | " + new_t)):
                continue
            role = " / ".join(x for x in (r.get("role1"), r.get("role2")) if x)
            m = re.search(r"url=([^|}\s]+)", r.get("ref", ""))
            link = m.group(1) if m else "https://liquipedia.net/%s/%s" % (wiki, quote(players[0][0].replace(" ", "_")))
            who = ", ".join("%s (%s)" % (nm, f.upper() or "?") for nm, f in players)
            title = "%s transfer: %s | %s -> %s%s" % (game, who, old_t, new_t, (" [%s]" % role) if role else "")
            who_ar = "، ".join("%s (%s)" % (nm, tracker.FLAG_AR.get(f, f.upper() or "?")) for nm, f in players)
            ar = lambda t: "بدون فريق" if t in ("None", "") else t
            title_ar = "🔁 %s: %s من %s إلى %s" % (game, who_ar, ar(old_t), ar(new_t))
            items.append({
                "title": title[:300], "link": link,
                "desc": "Confirmed Liquipedia transfer. Game: %s. Date: %s. Players (country code): %s. From: %s. To: %s.%s" % (
                    game, date, who, old_t, new_t, (" Role: %s." % role) if role else ""),
                "publisher": "Liquipedia", "feed": "Liquipedia", "lang": "en",
                "date": parse_date(date + "T12:00:00+00:00"), "image": None,
                "uid": "lq:%s:%s:%s:%s" % (wiki, date, who, new_t),
                "title_ar": title_ar, "summary_ar": "انتقال مؤكد في Liquipedia بتاريخ %s%s." % (
                    tracker.ar_date(date), ("، الدور: %s" % role) if role else ""), "game": game,
            })
    return items


def liquipedia_round(st):
    wikis = S.LIQUIPEDIA_WIKIS
    start = st.get("lq_index", 0) % len(wikis)
    pick = [wikis[(start + k) % len(wikis)] for k in range(min(LQ_PER_RUN, len(wikis)))]
    st["lq_index"] = (start + len(pick)) % len(wikis)
    out = []
    for n, (wiki, game) in enumerate(pick):
        if n:
            time.sleep(3)       # Liquipedia API rule: max one request per 2 seconds
        got = liquipedia_transfers(wiki, game)
        if got is None:
            continue
        seeded = st.setdefault("lq_seeded", [])
        if wiki not in seeded:
            # first time on this wiki: remember existing rows, post only rows added later
            for it in got:
                st["seen"][item_id(it)] = time.time()
            seeded.append(wiki)
            log("  Liquipedia %s: first visit, %d existing Arab transfers saved" % (wiki, len(got)))
            continue
        log("  Liquipedia %s: %d Arab transfers" % (wiki, len(got)))
        out += got
    return out


def title_key(t):
    t = re.sub(r"[ً-ْـ]", "", t.lower())      # tashkeel / tatweel
    t = re.sub(r"[أإآ]", "ا", t).replace("ة", "ه").replace("ى", "ي")
    t = re.sub(r"[^\w]+", " ", t)
    return " ".join(t.split())[:120]


def item_id(it):
    return hashlib.sha1(it.get("uid", it["link"]).encode("utf-8")).hexdigest()[:16]


def collect(st, first_run):
    feeds = S.all_feeds()
    log("Fetching %d feeds..." % len(feeds))
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda f: parse_feed(*f), feeds))
    if os.environ.get("NO_LIQUIPEDIA") != "1":
        results.append(liquipedia_round(st))
    now = datetime.now(timezone.utc)
    max_age = timedelta(hours=FIRST_RUN_HOURS if first_run else MAX_AGE_HOURS)
    seen_titles = {t[0] for t in st["titles"]}
    out, run_titles, run_ids = [], set(), set()
    raw = 0
    for items in results:
        for it in items:
            raw += 1
            it["id"] = item_id(it)
            key = title_key(it["title"])
            if it["id"] in st["seen"] or it["id"] in run_ids or key in seen_titles or key in run_titles:
                continue
            age_limit = timedelta(hours=36) if it["feed"] == "Liquipedia" else max_age
            if it["date"] and now - it["date"] > age_limit:
                continue
            if any(b.lower() in it["publisher"].lower() for b in S.BLOCKED_PUBLISHERS):
                continue
            if BLOCKED_RE.search(it["title"]):
                continue
            text = it["title"] + " " + it["desc"]
            if not ESPORTS_RE.search(text):
                continue
            if it["lang"] == "en" and it["feed"] != "Liquipedia" and not ARAB_RE.search(text):
                continue
            run_ids.add(it["id"])
            run_titles.add(key)
            it["key"] = key
            out.append(it)
    out.sort(key=lambda i: i["date"] or now)
    log("Raw items: %d, candidates after filters: %d" % (raw, len(out)))
    return out


# ------------------------------------------------------------------ AI
SYSTEM_PROMPT = """أنت محرر أخبار رياضات إلكترونية عربي دقيق جدا.
مهمتك: فرز أخبار وتحديد ما يخص مشهد الرياضات الإلكترونية العربي فقط، ثم كتابة عنوان وملخص بالعربية الفصحى.

يُقبل الخبر (keep=true) فقط إذا كان عن الرياضات الإلكترونية التنافسية ويخص طرفا عربيا:
فريق أو منظمة عربية (مثل Team Falcons وTwisted Minds وAl Qadsiah وNigma Galaxy وGeekay وAnubis وR8 وPOWR وأندية الدوري السعودي والخليجي في الإيسبورت)،
أو لاعبا أو مدربا أو صانع محتوى تنافسيا عربيا، أو اتحادا أو منتخبا عربيا، أو بطولة في دولة عربية أو تنظمها جهة عربية (مثل Esports World Cup وEsports Nations Cup وبطولات الاتحادات العربية والجامعات)،
أو استثمارا أو قرارا عربيا مؤثرا في الإيسبورت (مثل Savvy Games Group وEWC Foundation).

أخبار Liquipedia (publisher = Liquipedia) انتقالات مؤكدة فيها لاعب أو فريق عربي: اقبلها دائما بتصنيف "انتقالات"، واكتب العنوان بصيغة مثل "Team Falcons تضم اللاعب X في Valorant" أو "اللاعب السعودي X يغادر فريق Y". "Retired" تعني اعتزال، و"Inactive" تعني غير نشط، و"None" تعني بلا فريق.

يُرفض الخبر (keep=false) إذا كان: عن ألعاب عامة غير تنافسية، أو مراجعات وعروض وتخفيضات وأجهزة، أو كرة قدم ورياضة تقليدية، أو سياسة، أو خبرا عالميا لا يذكر أي طرف عربي، أو إعلانا تجاريا، أو غير واضح المضمون.

قواعد الكتابة:
- title_ar: عنوان خبري عربي فصيح قصير وواضح (حتى 14 كلمة) بلا تشكيل.
- summary_ar: جملة أو جملتان بالعربية الفصحى تلخص الخبر. لا تضف أي معلومة غير موجودة في النص المعطى إطلاقا. إذا لم تكفِ المعلومات اكتب جملة واحدة تعيد صياغة العنوان فقط.
- اكتب أسماء الألعاب والفرق والبطولات بالإنجليزية كما هي (Valorant, CS2, PUBG Mobile, Team Falcons, Esports World Cup).
- category: واحدة من [بطولة, فريق, منظمة, لاعب, انتقالات, اتحاد, منتخب, نتيجة, استثمار, عام].
- game: اسم اللعبة بالإنجليزية أو "" إن لم توجد.
- entities: قائمة الأطراف العربية المذكورة (فرق، لاعبون، اتحادات، دول، بطولات).
- importance: 1 عادي، 2 مهم، 3 عاجل أو كبير جدا (فوز بلقب كبير، إعلان رسمي ضخم).
- duplicate_of: إذا كان الخبر نفس حدث خبر آخر في هذه الدفعة (اكتب id الخبر الأول) أو نفس حدث أحد "الأخبار المنشورة مؤخرا" (اكتب "recent")، وإلا null.

أعد JSON فقط بهذا الشكل:
{"items":[{"id":"...","keep":true,"category":"...","game":"...","title_ar":"...","summary_ar":"...","entities":["..."],"importance":1,"duplicate_of":null}]}"""


class RateLimited(Exception):
    pass


def ai_request(messages, model):
    body = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }).encode("utf-8")
    req = urllib.request.Request(AI_URL, data=body, method="POST", headers={
        "Authorization": "Bearer " + GH_TOKEN,
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                import gzip
                raw = gzip.decompress(raw)
            raw = raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")[:300]
        if e.code == 429:
            raise RateLimited(msg)
        raise RuntimeError("HTTP %s: %s" % (e.code, msg))
    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError("bad response: %r" % raw[:300])
    m = re.search(r"\{.*\}", content, re.S)
    if not m:
        raise RuntimeError("no JSON in content: %r" % content[:300])
    return json.loads(m.group(0))


def ai_judge(batch, recent):
    payload = {
        "recent_posted": recent[-40:],
        "items": [{
            "id": it["id"],
            "title": it["title"],
            "text": it["desc"][:400],
            "publisher": it["publisher"],
        } for it in batch],
    }
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    last = None
    for model in (MODEL, FALLBACK_MODEL):
        try:
            res = ai_request(messages, model)
            return {r.get("id"): r for r in res.get("items", []) if isinstance(r, dict)}
        except RateLimited:
            raise
        except Exception as e:  # noqa
            last = e
            log("  ! AI error with", model, ":", str(e)[:200])
    raise RuntimeError(str(last))


def keyword_judge(it):
    """Fallback when AI is unavailable: strict keyword rules, original title."""
    text = it["title"] + " " + it["desc"]
    if it["feed"] == "Liquipedia":
        return {"id": it["id"], "keep": True, "category": "انتقالات", "game": it.get("game", ""),
                "title_ar": it.get("title_ar") or it["title"], "summary_ar": it.get("summary_ar", ""),
                "entities": [], "importance": 1, "duplicate_of": None, "fallback": True, "liquipedia": True}
    if re.search(r"فالكونز|تويستد|Team Falcons|Twisted Minds|Esports World Cup|Esports Nations Cup", text, re.I):
        return {"id": it["id"], "keep": True, "category": "عام", "game": "", "title_ar": it["title"],
                "summary_ar": "", "entities": [], "importance": 1, "duplicate_of": None, "fallback": True}
    strong = re.search(r"رياضات ال?[إا]لكترونية|[إا]يسبورت|[إا]ي سبورت|esport", text, re.I)
    arab = ARAB_RE.search(text) or re.search(
        r"سعود|السعودية|الرياض|جدة|الإمارات|دبي|أبوظبي|قطر|الدوحة|الكويت|البحرين|عمان|الأردن|الأردني|مصر|المصري|المغرب|تونس|الجزائر|العراق|لبنان|فلسطين|سوريا|ليبيا|عربي|العربية|فالكونز|تويستد", text)
    keep = bool(strong and arab)
    return {"id": it["id"], "keep": keep, "category": "عام", "game": "",
            "title_ar": it["title"], "summary_ar": "", "entities": [], "importance": 1,
            "duplicate_of": None, "fallback": True}


# ------------------------------------------------------------------ discord
def post_discord(it, j):
    cat = j.get("category") or "عام"
    if cat not in S.CATEGORY_COLORS:
        cat = "عام"
    imp = int(j.get("importance") or 1)
    title = (j.get("title_ar") or it["title"]).strip()
    if imp >= 3:
        title = "🔴 عاجل | " + title
    desc = (j.get("summary_ar") or "").strip()
    if it["lang"] == "en" and not j.get("fallback") and it["feed"] != "Liquipedia":
        desc = (desc + "\n\n" if desc else "") + "> " + it["title"][:250]
    fields = [{"name": "التصنيف", "value": cat, "inline": True}]
    if j.get("game"):
        fields.append({"name": "اللعبة", "value": str(j["game"])[:100], "inline": True})
    ents = [str(e) for e in (j.get("entities") or []) if e][:6]
    if ents:
        fields.append({"name": "الأطراف", "value": "، ".join(ents)[:1000], "inline": False})
    embed = {
        "title": title[:250],
        "url": it["link"],
        "description": desc[:3500],
        "color": S.CATEGORY_COLORS[cat],
        "fields": fields,
        "footer": {"text": "المصدر: %s" % it["publisher"][:100]},
    }
    if it["date"]:
        embed["timestamp"] = it["date"].astimezone(timezone.utc).isoformat()
    if it.get("image"):
        embed["thumbnail"] = {"url": it["image"]}
    return send_embed(embed)


def send_embed(embed):
    body = {"username": "إيسبورت عربي", "embeds": [embed], "allowed_mentions": {"parse": []}}
    if DRY_RUN:
        log("  [DRY] %s | %s" % (embed["title"], embed.get("url", "")[:80]))
        return True
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    for attempt in range(4):
        req = urllib.request.Request(WEBHOOK + "?wait=true", data=data, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30):
                return True
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")
            if e.code == 429:
                try:
                    wait = float(json.loads(txt).get("retry_after", 5))
                except ValueError:
                    wait = 5
                time.sleep(min(wait, 60) + 0.5)
                continue
            if e.code == 400 and "thumbnail" in embed:   # bad image url
                embed.pop("thumbnail")
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                continue
            log("  ! Discord error", e.code, txt[:200])
            return False
        except Exception as e:  # noqa
            log("  ! Discord error", e)
            time.sleep(3)
    return False


# ------------------------------------------------------------------ main
def main():
    if not WEBHOOK and not DRY_RUN:
        sys.exit("DISCORD_WEBHOOK_URL secret is missing")
    st = load_state()
    first_run = not st["seen"]
    cands = collect(st, first_run)
    now = time.time()
    use_ai = bool(GH_TOKEN) and os.environ.get("NO_AI") != "1"
    judged = []          # (item, judgement)
    calls = 0
    for i in range(0, len(cands), BATCH_SIZE):
        batch = cands[i:i + BATCH_SIZE]
        if use_ai and calls >= MAX_AI_CALLS:
            log("AI call limit reached, %d items wait for next run" % (len(cands) - i))
            break
        res = None
        if use_ai:
            try:
                if calls:
                    time.sleep(5)       # free tier: 15 requests / minute
                calls += 1
                res = ai_judge(batch, st["recent"] + [j["title_ar"] for _, j in judged if j.get("keep")])
            except RateLimited as e:
                log("AI rate limited, rest waits for next run:", str(e)[:150])
                break
            except Exception as e:  # noqa
                log("AI unavailable, switching to keyword mode:", str(e)[:150])
                use_ai = False
        for it in batch:
            j = (res or {}).get(it["id"]) if res is not None else keyword_judge(it)
            if j is None:
                j = keyword_judge(it)
            judged.append((it, j))

    posted = 0
    for it, j in judged:
        keep = bool(j.get("keep")) and not j.get("duplicate_of")
        if keep and posted >= MAX_POSTS:
            log("Post limit reached, rest waits for next run")
            break
        ok = True
        if keep:
            ok = post_discord(it, j)
            if ok:
                posted += 1
                st["recent"].append(j.get("title_ar") or it["title"])
                time.sleep(1.2)
        else:
            reason = "dup:%s" % j.get("duplicate_of") if j.get("duplicate_of") else "not arab esports"
            log("  - skip (%s): %s" % (reason, it["title"][:90]))
        if ok:
            st["seen"][it["id"]] = now
            st["titles"].append([it["key"], now])
    if os.environ.get("NO_LIQUIPEDIA") != "1":
        log("Liquipedia tournaments...")
        try:
            n = tracker.run(st, lambda e: send_embed(e) and (time.sleep(1.2) or True))
            posted += n
        except Exception as e:  # noqa  - never lose the news state because of the tracker
            log("  ! tracker error:", type(e).__name__, str(e)[:200])
    if not DRY_RUN:
        save_state(st)
    log("Done. judged=%d posted=%d ai_calls=%d" % (len(judged), posted, calls))


if __name__ == "__main__":
    main()
