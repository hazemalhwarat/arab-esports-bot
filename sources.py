# -*- coding: utf-8 -*-
"""Sources and keyword lists for the Arab esports news bot.
Edit this file to add or remove sources, teams, players or keywords."""

from urllib.parse import quote

# ---------------------------------------------------------------- Google News
def gnews(query, lang="ar", country="SA"):
    if lang == "ar":
        tail = "&hl=ar&gl=%s&ceid=%s:ar" % (country, country)
    else:
        tail = "&hl=en-US&gl=US&ceid=US:en"
    return "https://news.google.com/rss/search?q=" + quote(query + " when:1d") + tail

GNEWS_AR = [
    '"الرياضات الإلكترونية"',
    '"الرياضات الالكترونية"',
    '"رياضات إلكترونية"',
    '"كأس العالم للرياضات الإلكترونية"',
    '"كأس الأمم للرياضات الإلكترونية"',
    '"الاتحاد السعودي للرياضات الإلكترونية"',
    '"اتحاد الرياضات الإلكترونية"',
    '"منتخب" "الرياضات الإلكترونية"',
    'فالكونز OR "تويستد مايندز" OR "القادسية" إلكترونية',
    'بطولة (ببجي OR فالورانت OR فورتنايت OR "كاونتر سترايك" OR "ليغ أوف ليجندز" OR دوتا OR "روكيت ليغ" OR تيكن)',
    '"الألعاب الإلكترونية" بطولة',
    'إيسبورتس OR ايسبورتس OR "إي سبورتس"',
]
GNEWS_AR_COUNTRIES = ["SA", "EG", "AE"]  # first 3 queries also run on these editions

GNEWS_EN = [
    '"Team Falcons" OR "Twisted Minds" OR "Al Qadsiah" esports',
    '"Nigma Galaxy" OR "Geekay Esports" OR "Anubis Gaming" OR "R8 Esports" OR "POWR Esports"',
    '"Esports World Cup" OR "Esports Nations Cup"',
    '"Saudi Esports Federation" OR "Saudi esports" OR "Riyadh" esports',
    'esports (UAE OR Dubai OR "Abu Dhabi" OR Qatar OR Kuwait OR Bahrain OR Oman)',
    'esports (Jordan OR Egypt OR Morocco OR Tunisia OR Algeria OR Iraq OR MENA OR Arab)',
    'MSDossary OR "Savvy Games Group" OR "EWC Foundation"',
]

def google_feeds():
    out = []
    for i, q in enumerate(GNEWS_AR):
        countries = GNEWS_AR_COUNTRIES if i < 3 else ["SA"]
        for c in countries:
            out.append(("Google News", gnews(q, "ar", c), "ar"))
    for q in GNEWS_EN:
        out.append(("Google News", gnews(q, "en"), "en"))
    return out

# ---------------------------------------------------------------- RSS sites
# (name, url, language). Every item still has to pass the filters + AI.
RSS_FEEDS = [
    ("True Gaming", "https://www.true-gaming.net/home/feed/", "ar"),
    ("VGA4A", "https://www.vga4a.com/feed/", "ar"),
    ("عرب هاردوير", "https://arabhardware.net/feed", "ar"),
    ("IGN الشرق الأوسط", "https://me.ign.com/ar/feed.xml", "ar"),
    ("Esports.gg", "https://www.esports.gg/feed/", "en"),
    ("Esports Insider", "https://esportsinsider.com/feed", "en"),
    ("Esports News UK", "https://esports-news.co.uk/feed/", "en"),
    ("Strafe", "https://www.strafe.com/news/rss/", "en"),
    ("Dexerto", "https://www.dexerto.com/feed/", "en"),
    ("VLR.gg", "https://www.vlr.gg/rss", "en"),
    ("Esports.net", "https://www.esports.net/feed/", "en"),
]

# ---------------------------------------------------------------- Liquipedia
# Transfers pages are read through the official API (max 1 parse / 30 s),
# a few wikis per run in rotation. Only rows with an Arab player or team pass.
LIQUIPEDIA_WIKIS = [
    ("counterstrike", "CS2"), ("valorant", "Valorant"), ("dota2", "Dota 2"),
    ("leagueoflegends", "League of Legends"), ("rocketleague", "Rocket League"),
    ("pubgmobile", "PUBG Mobile"), ("pubg", "PUBG"), ("apexlegends", "Apex Legends"),
    ("overwatch", "Overwatch"), ("rainbowsix", "Rainbow Six"), ("fortnite", "Fortnite"),
    ("mobilelegends", "Mobile Legends"), ("freefire", "Free Fire"),
    ("fighters", "Fighting games"), ("easportsfc", "EA SPORTS FC"),
    ("honorofkings", "Honor of Kings"), ("callofduty", "Call of Duty"),
    ("deadlock", "Deadlock"), ("marvelrivals", "Marvel Rivals"),
]
LIQUIPEDIA_PER_RUN = 4

ARAB_COUNTRIES = [
    "Saudi Arabia", "United Arab Emirates", "Egypt", "Jordan", "Kuwait", "Qatar",
    "Bahrain", "Oman", "Iraq", "Lebanon", "Syria", "Palestine", "Morocco", "Algeria",
    "Tunisia", "Libya", "Sudan", "Yemen", "Mauritania",
]
ARAB_TEAMS = [
    "Team Falcons", "Falcons", "Twisted Minds", "Al Qadsiah", "Nigma Galaxy", "Geekay",
    "Anubis Gaming", "R8 Esports", "POWR", "Al Hilal", "Al Nassr", "Al Ahli",
    "Al Ittihad", "Yalla Esports",
]

def all_feeds():
    return RSS_FEEDS + google_feeds()

# Publishers whose items are always dropped (spam / off-topic aggregators)
BLOCKED_PUBLISHERS = ["UA.NEWS", "ua.news"]

# Titles containing any of these are dropped (betting, predictions, live-score pages)
BLOCKED_TITLE_WORDS = [
    "Prediction Market", "Prediction", "Betting", "Odds", "Bet ", "Casino", "Schedule and Results",
    "مراهنات", "مراهنة", "رهان", "كازينو", "النتيجة المباشرة", "بث مباشر",
]

# ---------------------------------------------------------------- keywords
# An item must match ESPORTS (any language) to reach the AI.
ESPORTS_WORDS = [
    "رياضات إلكترونية", "الرياضات الإلكترونية", "رياضات الكترونية", "الرياضات الالكترونية",
    "إلكترونية", "الكترونية", "إيسبورت", "ايسبورت", "إي سبورت", "الألعاب الإلكترونية",
    "بطولة", "بطولات", "منتخب", "لاعب", "فريق", "نادي", "كأس العالم",
    "ببجي", "فالورانت", "فورتنايت", "كاونتر", "دوتا", "ليغ أوف", "ليج أوف", "تيكن",
    "ستريت فايتر", "روكيت ليغ", "أبكس", "كول أوف ديوتي", "موبايل ليجندز", "فري فاير",
    "فيفا", "إي فوتبول", "فالكونز", "تويستد",
    "esport", "e-sport", "EWC", "tournament", "championship", "roster", "signs", "transfer",
    "Counter-Strike", "CS2", "Valorant", "VALORANT", "League of Legends", "Dota", "PUBG",
    "Fortnite", "Rocket League", "Tekken", "Street Fighter", "Apex", "Call of Duty",
    "Overwatch", "Rainbow Six", "EA FC", "EA SPORTS FC", "eFootball", "Free Fire",
    "Mobile Legends", "MLBB", "Honor of Kings", "Chess", "Fatal Fury", "StarCraft",
]

# English items must ALSO match an Arab entity to reach the AI
# (Arabic-language items are judged by the AI directly).
ARAB_WORDS = [
    "Falcons", "Twisted Minds", "Qadsiah", "Qadsia", "Nigma Galaxy", "Geekay", "Anubis",
    "R8 Esports", "POWR", "Al Hilal", "Al-Hilal", "Al Nassr", "Al-Nassr", "Al Ahli",
    "Al-Ahli", "Al Ittihad", "Yalla Esports", "MSDossary", "Msdossary",
    "Esports World Cup", "EWC", "Esports Nations Cup", "Gamers8", "Riyadh Season",
    "Savvy Games", "Saudi", "Riyadh", "Jeddah", "KSA", "UAE", "Emirat", "Dubai",
    "Abu Dhabi", "Qatar", "Doha", "Kuwait", "Bahrain", "Oman", "Jordan", "Amman",
    "Egypt", "Cairo", "Morocco", "Tunisia", "Algeria", "Iraq", "Lebanon", "Palestin",
    "Syria", "Libya", "Sudan", "Yemen", "MENA", "Arab",
]

# Category -> embed colour
CATEGORY_COLORS = {
    "بطولة": 0x32C9E5,
    "فريق": 0xF5A623,
    "منظمة": 0xF5A623,
    "لاعب": 0x7ED321,
    "انتقالات": 0xBD10E0,
    "اتحاد": 0x4A90E2,
    "منتخب": 0x2ECC71,
    "نتيجة": 0xE74C3C,
    "استثمار": 0xF8E71C,
    "عام": 0x95A5A6,
}
