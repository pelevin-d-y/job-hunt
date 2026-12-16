"""Сборщик вакансий: ATS-борды, агрегаторы, RU-площадки, фильтры и проверка живости."""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from src import config, feeds
from src.feeds import BROWSER_UA, get, job, strip_html

# ---------- Регулярки для проверки удалёнки и живости ----------
NEG_REMOTE = [
    (
        r"(must|need to|required to|should|expected to)( currently)? (be )?(located|based|resid\w*|live|living|reside) (with)?in (the )?(?!emea|europe|the emea)[a-z .]{2,30}",
        "требуется проживание в конкретной стране",
    ),
    (
        r"(authori[sz]ed|authori[sz]ation|eligible|eligibility|right) to work in (the )?(us|u\.s\.|usa|united states|uk|united kingdom|canada|eu|european union|[a-z]+)",
        "требуется местное разрешение на работу",
    ),
    (
        r"\b(us|u\.s\.|uk|canada|usa)[- ]based (only|candidates|applicants)|\b(us|uk|canada)[- ]based\b(?! company| startup| headquarters)",
        "только US/UK/Canada",
    ),
    (
        r"(remote|hires?|hiring|candidates)[^.\n]{0,30}(within|in) the (united states|us|u\.s\.|uk|united kingdom)\b",
        "удалёнка только внутри US/UK",
    ),
    (
        r"\b(est|pst|cst|mst|et|pt|ct)\b[^.\n]{0,20}(time ?zones?|hours)|(time ?zones?|hours)[^.\n]{0,25}\b(est|pst|cst|et|pt|ct)\b|us time ?zones?|north american? (time ?zones?|hours)|americas time",
        "US time zones",
    ),
    (
        r"(open to|hiring in|hire in|available in) (the following|these) (countries|locations)",
        "ограниченный список стран",
    ),
    (
        r"\b(?:on[- ]?site|hybrid) only|mandatory office|must (?:work|come) (?:at|from|into) (?:our |the )?office",
        "требуется офис",
    ),
    (
        r"только (?:в офисе|гибрид)|обязательн\w* посещени\w* офиса|гражданство рф обязательно",
        "требуется офис или гражданство",
    ),
]

POS_DESC = [
    (
        r"(remote|hire|hiring|candidates|work from|located|based|live|reside)[^.\n]{0,30}\b(anywhere in the world|anywhere|worldwide|global\b|any country|any location)\b",
        "worldwide",
    ),
    (
        r"из любой точки мира|удал[её]н\w* (?:из|по|в пределах|только из) (?:рф|россии|грузии|снг)\b",
        "удалённо",
    ),
    (r"\b(work|remote) from anywhere\b|\banywhere in the world\b", "work from anywhere"),
    (
        r"(remote|based|located|hiring|hire|candidates|anywhere)[^.\n]{0,30}\bemea\b|\bemea\b[^.\n]{0,20}(time ?zones?|remote|hours|based)",
        "EMEA",
    ),
]

TZ_RANGE = re.compile(
    r"(?:utc|gmt)\s*([+\-−–]\s*\d{1,2})\s*(?:to|and|-|–|through)\s*(?:utc|gmt)?\s*([+\-−–]\s*\d{1,2})",
    re.I,
)
COUNTRY_LIST_HINT = re.compile(
    r"(germany|netherlands|poland|spain|portugal|france|ireland|united kingdom|uk)\b",
    re.I,
)
REMOTEISH = re.compile(
    r"remote|anywhere|worldwide|global|emea|europe|distributed|international|see text",
    re.I,
)
ANYWHERE_IN = re.compile(r"\banywhere (?:within|in|across) (?:the )?([a-z]+)", re.I)
REMOTE = re.compile(r"\bremote\b|удал[её]н|дистанцион|work from anywhere", re.I)

CLOSED = re.compile(
    r"no longer (accepting|available|open|active|taking)|position (has been|is) (filled|closed)|job (has )?expired|"
    r"this job (is|has) (closed|expired|been filled)|posting (has )?(closed|expired)|job not found|page not found|"
    r"applications? (are|is) (now )?closed|this (role|position|opening) is (no longer|closed)|"
    r"the job you are looking for|couldn.t find (that|this) job|404 not found",
    re.I,
)
RU_ARCHIVED = re.compile(
    r'(?:&#34;|&quot;|")(archived|closedForApplicants)(?:&#34;|&quot;|"):\s*(true|false)'
)
ATS_LINK = re.compile(
    r"https?://(?:job-boards|boards)\.greenhouse\.io/(\w[\w-]*)/jobs/(\d+)|"
    r"https?://jobs\.lever\.co/([\w.-]+)/([0-9a-f-]{36})|"
    r"https?://jobs\.ashbyhq\.com/([\w.%-]+)/([0-9a-f-]{36})",
    re.I,
)


def _join_rx(patterns: list[str]) -> re.Pattern | None:
    cleaned = [p for p in (patterns or []) if p]
    return re.compile("|".join(cleaned), re.I) if cleaned else None


class Filters:
    """Скомпилированные фильтры из config.toml."""

    def __init__(self, cfg: dict):
        search = cfg.get("search") or {}
        geo = cfg.get("geo") or {}
        self.max_age_days = int(search.get("max_age_days", 21))
        self.max_age_ats_days = int(search.get("max_age_ats_days", 45))
        self.title_inc = _join_rx(search.get("title_include") or [])
        self.title_exc = _join_rx(search.get("title_exclude") or [])
        self.primary_stack = _join_rx(search.get("primary_stack") or [])
        self.other_stack = _join_rx(search.get("other_stack_exclude") or [])

        self.remote_only = bool(geo.get("remote_only", True))
        local_list = geo.get("local_locations") or []
        wide_list = geo.get("wide_remote") or []
        good_list = geo.get("good_locations") or []
        self.local_rx = _join_rx(local_list)
        self.wide_rx = _join_rx([rf"\b{w}\b" if re.fullmatch(r"\w+", w) else w for w in wide_list])
        self.good_loc_rx = _join_rx([*local_list, *wide_list, *good_list])
        self.excluded_loc_rx = _join_rx(geo.get("excluded_locations") or [])
        self.anywhere_allowed = {x.lower() for x in (geo.get("anywhere_in_allowed") or [])}
        self.anywhere_unclear = {x.lower() for x in (geo.get("anywhere_in_unclear") or [])}
        utc = geo.get("utc_range") or []
        self.utc_range = (int(utc[0]), int(utc[1])) if len(utc) == 2 else None

    def title_ok(self, title: str) -> bool:
        if self.title_inc and not self.title_inc.search(title):
            return False
        if self.title_exc and self.title_exc.search(title):
            return False
        if self.other_stack and self.other_stack.search(title):
            return bool(self.primary_stack and self.primary_stack.search(title))
        return True

    def location_ok(self, j: dict) -> bool:
        loc = j["location"]
        if not loc:
            return True
        if self.local_rx and self.local_rx.search(loc) and not (
            self.excluded_loc_rx and self.excluded_loc_rx.search(loc)
        ):
            return True
        if self.good_loc_rx and self.good_loc_rx.search(loc):
            stripped = re.sub(r"remote|[-–(),/|]", " ", loc, flags=re.I)
            if self.excluded_loc_rx and self.excluded_loc_rx.search(stripped) and not (
                self.wide_rx and self.wide_rx.search(loc)
            ):
                return False
            return True
        if j.get("remote"):
            return not (self.excluded_loc_rx and self.excluded_loc_rx.search(loc))
        return False

    def remote_verdict(self, j: dict) -> tuple[str, str]:
        loc = j["location"].strip()
        if j["source"] in ("hh", "habr"):
            if j.get("remote"):
                return "yes", "удалённо по данным площадки" + (f" (регион «{loc[:60]}»)" if loc else "")
            if not self.remote_only and self.local_rx and self.local_rx.search(loc):
                return "yes", f"формат площадки, регион «{loc[:60]}»"
            return "no", f"на странице нет удалённого формата (регион «{loc[:60]}»)"

        desc = (j.get("desc") or "").lower()
        excluded = bool(self.excluded_loc_rx and self.excluded_loc_rx.search(loc))
        local = bool(self.local_rx and self.local_rx.search(loc) and not excluded)
        wide = bool(self.wide_rx and self.wide_rx.search(loc))

        if not self.remote_only and local:
            return "yes", f"подходящая локация: «{loc[:80]}»"

        if re.search(r"\b(on[- ]?site|hybrid)\b", loc, re.I) and not REMOTE.search(loc):
            return "no", "офис или гибрид"
        remote = j.get("remote") or REMOTE.search(loc) or REMOTE.search(desc)
        if not remote:
            return "no", "нет подтверждения удалёнки"
        if loc and self.excluded_loc_rx and self.excluded_loc_rx.search(re.sub(r"(?i)remote", " ", loc)) and not wide:
            return "no", f"локация вне допустимых регионов: «{loc[:80]}»"
        if not local and loc.count(",") >= 2 and COUNTRY_LIST_HINT.search(loc) and not wide:
            return "no", "ограниченный список стран без целевой локации"
        if loc and not local and not REMOTEISH.search(loc) and not j.get("remote"):
            return "no", f"похоже на офис: «{loc[:80]}»"

        for rx, why in NEG_REMOTE:
            for m in re.finditer(rx, desc, re.I):
                a = max(desc.rfind(".", 0, m.start()), desc.rfind("\n", 0, m.start())) + 1
                b = min([x for x in (desc.find(".", m.end()), desc.find("\n", m.end())) if x != -1] or [len(desc)])
                if why == "US time zones" and re.search(r"emea|europe|\beu\b|cet", desc[a:b], re.I):
                    continue
                return "no", f"{why}: «{desc[a:b].strip()[:140]}»"

        if re.search(
            r"\b(?:us|uk|canada|usa|eu)[- ]only\b|remote\s*[(\-: ]+(?:us|usa|canada|uk)\s*(?:only|[|)]|$)",
            desc,
        ):
            return "no", "ограниченная география удалёнки"

        if (
            j["source"] in ("rocketship", "wellfound", "djinni", "linkedin", "getmatch")
            and loc
            and not local
            and not re.search(r"anywhere|worldwide|global|emea|europe|весь мир|^remote$|^world$", loc, re.I)
        ):
            return "no", f"ограниченная локация: {loc[:80]}"

        for region in ANYWHERE_IN.findall((loc + "\n" + desc).lower()):
            if region in self.anywhere_unclear:
                return "unclear", f"{region.title()}, уточнить страну найма"
            if region not in self.anywhere_allowed:
                return "no", f"удалёнка ограничена регионом ({region})"

        if self.utc_range:
            min_utc, max_utc = self.utc_range
            for m in TZ_RANGE.finditer(loc + "\n" + desc):
                lo, hi = sorted((_num(m.group(1)), _num(m.group(2))))
                if hi < min_utc or lo > max_utc:
                    return "no", f"часовой пояс вне UTC+{min_utc}/+{max_utc}: {m[0]}"
                if not (local or wide):
                    return "unclear", f"часы {m[0]}, уточнить страну найма"

        if local:
            return "yes", f"remote, локация: «{loc[:80]}»"
        if j["source"] == "getmatch" and "весь мир" in loc.lower():
            return "yes", f"удалённо, getmatch: «{loc[:80]}»"
        if (
            loc
            and re.search(r"remote", loc, re.I)
            and not re.search(
                r"anywhere|worldwide|global|emea|europe|international|distributed|see text|cet|utc|gmt",
                loc,
                re.I,
            )
            and re.sub(r"(?i)remote|[-–(),/|:;]| |\bonly\b", "", loc)
        ):
            return "no", f"удалёнка только в одной стране: «{loc[:80]}»"
        if wide:
            return "yes", f"география — «{loc[:80]}»"
        for rx, why in POS_DESC:
            m = re.search(rx, desc, re.I)
            if m:
                return "yes", f"{why}: «{m.group(0)[:120]}»"
        overlap = re.search(r"(?:[0-9]+\+? (?:h|hours) )?overlap.{0,18}\b(?:cet|emea|europe)\b", desc)
        return "unclear", overlap[0].strip(" |(") if overlap else f"страна найма не подтверждена ({loc[:60]})"


def _num(x: str) -> int:
    return int(re.sub(r"[−–]", "-", x).replace(" ", ""))


def norm_key(j: dict) -> str:
    return re.sub(r"\W+", " ", f"{j['company']} {j['title']}".lower()).strip()


# ---------- ATS-борды и агрегаторы ----------
def greenhouse(slug: str):
    d = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    company = slug
    out = []
    for j in d.get("jobs", []):
        company = j.get("company_name") or company
        out.append(
            job(
                "gh",
                f"{slug}/{j['id']}",
                company,
                j["title"],
                (j.get("location") or {}).get("name", ""),
                j["absolute_url"],
                j.get("first_published") or j.get("updated_at"),
                desc="",
                remote=None,
            )
            | {"_gh": (slug, j["id"])}
        )
    return out


def greenhouse_desc(slug: str, jid) -> str:
    d = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}")
    return strip_html(d.get("content", ""))[:6000]


def lever(slug: str):
    d = get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    out = []
    for j in d:
        cat = j.get("categories") or {}
        locs = ", ".join(cat.get("allLocations") or [cat.get("location", "")])
        sal = j.get("salaryRange") or {}
        s = f"{sal.get('min')}-{sal.get('max')} {sal.get('currency', '')} {sal.get('interval', '')}" if sal else ""
        out.append(
            job(
                "lever",
                j["id"],
                slug,
                j["text"],
                locs,
                j["hostedUrl"],
                j.get("createdAt"),
                s,
                j.get("descriptionPlain") or j.get("description", ""),
                remote=(j.get("workplaceType") == "remote") or None,
            )
        )
    return out


def ashby(slug: str):
    d = get(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(slug)}?includeCompensation=true")
    out = []
    for j in d.get("jobs", []):
        if not j.get("isListed", True):
            continue
        locs = [j.get("location", "")] + [l.get("location", "") for l in j.get("secondaryLocations") or []]
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        out.append(
            job(
                "ashby",
                j.get("id") or j["jobUrl"],
                slug,
                j["title"],
                ", ".join(x for x in locs if x),
                j["jobUrl"],
                j.get("publishedAt"),
                comp,
                j.get("descriptionPlain", ""),
                remote=j.get("isRemote") or j.get("workplaceType") == "Remote" or None,
            )
        )
    return out


def remotive(queries: list[str]):
    out = []
    for q in queries:
        for j in get(f"https://remotive.com/api/remote-jobs?{q}").get("jobs", []):
            out.append(
                job(
                    "remotive",
                    j["id"],
                    j["company_name"],
                    j["title"],
                    j.get("candidate_required_location", ""),
                    j["url"],
                    j.get("publication_date"),
                    j.get("salary", ""),
                    j.get("description", ""),
                    True,
                )
            )
    return out


def remoteok():
    out = []
    for j in get("https://remoteok.com/api")[1:]:
        sal = f"${j['salary_min']}-{j['salary_max']}/yr" if j.get("salary_min") else ""
        out.append(
            job(
                "remoteok",
                j["id"],
                j.get("company", ""),
                j.get("position", ""),
                j.get("location", "") or "Remote",
                j.get("url", ""),
                j.get("date"),
                sal,
                j.get("description", ""),
                True,
            )
        )
    return out


def himalayas(queries: list[str]):
    out = []
    for q in queries:
        d = get("https://himalayas.app/jobs/api/search?" + urllib.parse.urlencode({"q": q, "limit": 50}))
        for j in d.get("jobs", []):
            loc = ", ".join(j.get("locationRestrictions") or []) or "Worldwide"
            sal = f"{j.get('minSalary')}-{j.get('maxSalary')} {j.get('currency', '')}" if j.get("minSalary") else ""
            out.append(
                job(
                    "himalayas",
                    j.get("guid") or j.get("applicationLink"),
                    j.get("companyName", ""),
                    j["title"],
                    loc,
                    j.get("applicationLink") or j.get("guid"),
                    j.get("pubDate"),
                    sal,
                    j.get("description") or j.get("excerpt", ""),
                    True,
                )
            )
    return out


def wwr(categories: list[str]):
    out = []
    for cat in categories:
        root = ET.fromstring(get(f"https://weworkremotely.com/categories/{cat}.rss", as_json=False))
        for it in root.iter("item"):
            t = it.findtext("title") or ""
            company, _, title = t.partition(": ")
            desc = it.findtext("description") or ""
            loc = it.findtext("region") or "Remote"
            out.append(
                job(
                    "wwr",
                    it.findtext("guid") or it.findtext("link"),
                    company,
                    title or t,
                    loc,
                    it.findtext("link"),
                    it.findtext("pubDate"),
                    "",
                    desc,
                    True,
                )
            )
    return out


def hn(flt: Filters):
    s = get(
        "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&query=who%20is%20hiring&hitsPerPage=3"
    )
    story = next(h for h in s["hits"] if "who is hiring" in h["title"].lower())
    item = get(f"https://hn.algolia.com/api/v1/items/{story['objectID']}", timeout=60)
    out = []
    for c in item.get("children", []):
        text = strip_html(c.get("text") or "")
        if re.match(r"seeking work|location:", text, re.I):
            continue
        if flt.title_inc and not flt.title_inc.search(text):
            continue
        if flt.remote_only and not REMOTE.search(text):
            continue
        first = text.split("\n", 1)[0]
        parts = [part.strip() for part in first.split("|")]
        company = parts[0][:60]
        match = flt.title_inc.search(text) if flt.title_inc else None
        fallback_title = match[0] if match else first[:100]
        title = next(
            (part for part in parts[1:] if (not flt.title_inc or flt.title_inc.search(part)) and len(part) < 105),
            fallback_title,
        )
        out.append(
            job(
                "hn",
                c["id"],
                company,
                title,
                "Remote (see text)" if REMOTE.search(text) else "",
                f"https://news.ycombinator.com/item?id={c['id']}",
                c.get("created_at"),
                "",
                text,
                bool(REMOTE.search(text)),
            )
        )
    return out


def hh(queries: list[str], remote_only: bool = True):
    out, failures = [], []
    for q in queries:
        params = {"text": q}
        if remote_only:
            params["work_format"] = "REMOTE"
        url = "https://hh.ru/search/vacancy/rss?" + urllib.parse.urlencode(params)
        try:
            items = ET.fromstring(get(url, as_json=False)).findall(".//item")
            if not items:
                raise ValueError("empty RSS")
        except Exception:
            try:
                out.extend(feeds.hh_search(q, remote_only=remote_only))
            except Exception as e:
                failures.append(f"{q}: {e}")
                if "CAPTCHA" in str(e):
                    break
            continue
        for it in items:
            d = strip_html(it.findtext("description") or "")
            field = lambda name: (re.search(name + r":\s*(.+)", d) or [None, ""])[1].strip()
            sal = field("Предполагаемый уровень месячного дохода")
            link = it.findtext("link") or ""
            out.append(
                job(
                    "hh",
                    link.rstrip("/").rsplit("/", 1)[-1],
                    field("Вакансия компании"),
                    it.findtext("title") or "",
                    field("Регион"),
                    link,
                    it.findtext("pubDate"),
                    "" if sal == "не указан" else sal,
                    "",
                    True if remote_only else None,
                )
            )
    return out, failures


def habr(queries: list[str], remote_only: bool = True):
    out = []
    for q in queries:
        for page_num in range(1, 6):
            params = {"q": q, "page": page_num}
            if remote_only:
                params["remote"] = "true"
            d = get("https://career.habr.com/api/frontend/vacancies?" + urllib.parse.urlencode(params))
            for j in d.get("list", []):
                out.append(
                    job(
                        "habr",
                        j["id"],
                        (j.get("company") or {}).get("title", ""),
                        j["title"],
                        ", ".join(l["title"] for l in j.get("locations") or []),
                        "https://career.habr.com" + j["href"],
                        (j.get("publishedDate") or {}).get("date"),
                        (j.get("salary") or {}).get("formatted", ""),
                        "",
                        bool(j.get("remoteWork")),
                    )
                )
            if page_num >= (d.get("meta") or {}).get("totalPages", 1):
                break
    return out


# ---------- Проверка живости страниц ----------
def http_status(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, r.read(5_000_000).decode("utf-8", "ignore"), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", url


def ats_alive(m):
    try:
        if m.group(1):
            get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}")
            return True
        if m.group(3):
            get(f"https://api.lever.co/v0/postings/{m.group(3)}/{m.group(4)}")
            return True
        if m.group(5):
            d = get(f"https://api.ashbyhq.com/posting-api/job-board/{m.group(5)}")
            return any(x.get("id") == m.group(6) for x in d.get("jobs", []))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise
    return None


def page_check(url: str, j: dict | None = None):
    code, body, final = http_status(url)
    if j is not None and code == 200:
        j["_page"] = strip_html(body)[:500_000]
    if code in (404, 410):
        return False, f"link gives HTTP {code}"
    if code != 200:
        return None, f"link gives HTTP {code}, could not verify"
    if re.search(r"[?&]error=true|/404\b|not[-_]found", final, re.I):
        return False, f"link redirects to an error page ({final[:80]})"
    m = CLOSED.search(body)
    if m:
        return False, f"page says «{m.group(0)}»"
    return True, "ссылка открывается (HTTP 200)"


def own_site_fallback(j: dict):
    slug = re.sub(r"[^a-z0-9]+", "-", j["title"].lower()).strip("-")
    company = re.sub(r"[^a-z0-9-]+", "", j["company"].lower())
    if not company or not slug:
        return None
    for base in (f"https://{company}.com/careers/{slug}", f"https://www.{company}.com/careers/{slug}"):
        try:
            code, body, _ = http_status(base)
        except Exception:
            continue
        if code == 200 and j["title"].strip().lower() in body.lower() and not CLOSED.search(body):
            j["_page"] = strip_html(body)[:500_000]
            return base
    return None


def ru_page(j: dict) -> bool:
    """Открывает страницу HH/Хабра один раз: текст, статус архива и формат работы."""
    try:
        code, body, final = http_status(j["url"])
    except Exception as e:
        j["_ru_alive"] = (None, f"check failed: {type(e).__name__}")
        return True
    if "/captcha" in final:
        j["_ru_alive"] = (None, "hh запросил CAPTCHA (rate limit), не проверено")
        return False
    if code in (404, 410):
        j["_ru_alive"] = (False, f"link gives HTTP {code}")
        return True
    m = RU_ARCHIVED.search(body) if code == 200 else None
    if not m:
        j["_ru_alive"] = (None, f"HTTP {code}, нет флага архива на странице")
        return True
    j["_ru_alive"] = (False, "вакансия в архиве") if m.group(2) == "true" else (True, "открыта, не в архиве")
    marker = 'data-qa="vacancy-description"' if j["source"] == "hh" else 'class="vacancy-description__text'
    j["desc"] = feeds.section(body, marker)[:6000]
    if not j["desc"] and j["_ru_alive"][0]:
        j["_ru_alive"] = (None, "нет текста описания")
    if j["source"] == "hh":
        j["remote"] = bool(re.search(r"удал[её]нно", feeds.section(body, 'data-qa="work-formats-text"'), re.I))
    return True


def liveness(j: dict):
    src = j["source"]
    if src == "hn":
        return True, "пост в свежем треде HN, статус найма уточнить"
    if src == "telegram":
        return True, "публичный пост доступен, статус найма уточнить"
    if src == "getmatch":
        return True, "активна на getmatch"
    if src in ("hh", "habr"):
        return j.get("_ru_alive", (None, "страница вакансии не открыта"))
    try:
        if src == "gh" and not j["desc"]:
            return False, "Greenhouse API: вакансия снята"
        ok, note = page_check(j["url"], j)
        if ok is False and src in ("ashby", "lever"):
            alt = own_site_fallback(j)
            if alt:
                j["url"] = alt
                return True, "открывается на сайте компании (HTTP 200)"
        if ok is not True:
            return ok, note
        if src in ("linkedin", "wellfound", "rocketship"):
            if not j.get("_page") or j["title"].lower() not in j["_page"].lower():
                return None, "название вакансии не найдено на странице"
            j["desc"] = (j["desc"] + "\n" + j["_page"])[:6000]
            return True, note
        if src in ("ashby", "lever", "gh"):
            return True, "API борда + ссылка открывается (HTTP 200)"
        _, body, final = http_status(j["url"])
        m = ATS_LINK.search(body) or ATS_LINK.search(final)
        if m:
            a = ats_alive(m)
            if a is False:
                return False, f"вакансия в ATS закрыта ({m.group(0)[:80]})"
            if a:
                j["apply_url"] = m.group(0)
                return True, "агрегатор + ATS компании открыты"
        return True, "страница доступна, нет отметки о закрытии"
    except Exception as e:
        return None, f"check failed: {type(e).__name__}"


def mark_seen():
    """Отмечает просмотренными только вакансии из последнего собранного дайджеста."""
    ddir = config.data_dir()
    seen_path = ddir / "seen.json"
    selected_path = ddir / "selected.json"
    if not selected_path.exists():
        print("selected.json не найден — нечего отмечать.")
        return
    seen = json.loads(seen_path.read_text(encoding="utf-8")) if seen_path.exists() else {}
    today = datetime.now().date().isoformat()
    jobs = json.loads(selected_path.read_text(encoding="utf-8"))
    for j in jobs:
        seen[j["key"]] = today
    tmp = seen_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(seen_path)
    print(f"Отмечено просмотренными: {len(jobs)}, всего в базе: {len(seen)}")


def build_tasks(cfg: dict, flt: Filters, companies: dict[str, list[str]]):
    src = cfg.get("sources") or {}
    q = src.get("queries") or {}
    remote_only = flt.remote_only
    tasks = []
    if src.get("greenhouse"):
        tasks += [(f"gh:{s}", lambda s=s: greenhouse(s)) for s in dict.fromkeys(companies.get("greenhouse") or [])]
    if src.get("lever"):
        tasks += [(f"lever:{s}", lambda s=s: lever(s)) for s in dict.fromkeys(companies.get("lever") or [])]
    if src.get("ashby"):
        tasks += [(f"ashby:{s}", lambda s=s: ashby(s)) for s in dict.fromkeys(companies.get("ashby") or [])]
    if src.get("remotive") and q.get("remotive"):
        tasks.append(("remotive", lambda: remotive(q["remotive"])))
    if src.get("remoteok"):
        tasks.append(("remoteok", remoteok))
    if src.get("himalayas") and q.get("himalayas"):
        tasks.append(("himalayas", lambda: himalayas(q["himalayas"])))
    if src.get("wwr") and q.get("wwr"):
        tasks.append(("wwr", lambda: wwr(q["wwr"])))
    if src.get("hn"):
        tasks.append(("hn", lambda: hn(flt)))
    if src.get("hh") and q.get("ru"):
        tasks.append(("hh", lambda: hh(q["ru"], remote_only=remote_only)))
    if src.get("habr") and q.get("ru"):
        tasks.append(("habr", lambda: habr(q["ru"], remote_only=remote_only)))
    if src.get("getmatch"):
        tasks.append((
            "getmatch",
            lambda: feeds.getmatch(
                q.get("getmatch_slug_include", ""),
                q.get("getmatch_slug_exclude", ""),
                remote_only=remote_only,
            ),
        ))
    if src.get("djinni"):
        tasks.append(("djinni", lambda: feeds.djinni(q.get("djinni_keyword", "JavaScript"), remote_only=remote_only)))
    if src.get("rocketship"):
        tasks.append(("rocketship", lambda: feeds.rocketship(q.get("rocketship_slug", "frontend-developer"))))
    if src.get("linkedin"):
        tasks.append((
            "linkedin",
            lambda: feeds.linkedin(
                q.get("linkedin_keywords", "React"),
                q.get("linkedin_location", "EMEA"),
                remote_only=remote_only,
            ),
        ))
    if src.get("telegram"):
        pat = q.get("telegram_title_pattern", "")
        for ch in q.get("telegram_channels") or []:
            tasks.append((f"telegram:{ch}", lambda ch=ch: feeds.telegram(ch, pat, remote_only=remote_only)))
    if src.get("wellfound"):
        for role in q.get("wellfound_roles") or []:
            tasks.append((f"wellfound:{role}", lambda r=role: feeds.wellfound(r, remote_only=remote_only)))
    if src.get("huntflow"):
        tasks.append((
            "careers:huntflow",
            lambda: feeds.careers("huntflow", huntflow_slug_include=q.get("huntflow_slug_include", "")),
        ))
    if src.get("yandex"):
        tasks.append((
            "careers:yandex",
            lambda: feeds.careers("yandex", yandex_professions=q.get("yandex_professions")),
        ))
    return tasks


def process(results, use_seen: bool, cfg: dict | None = None):
    cfg = cfg or config.load_config(allow_example=True)
    flt = Filters(cfg)
    ddir = config.data_dir()
    seen_path = ddir / "seen.json"
    out_path = ddir / "jobs_new.json"
    unclear_path = ddir / "jobs_unclear.json"
    report_path = ddir / "collect_report.json"
    queue_path = ddir / "queue.json"

    report = {"ok": {}, "failed": {}}
    all_jobs = []
    for name, jobs, err in results:
        if err:
            report["failed"][name] = err
        if not err or jobs:
            report["ok"][name] = len(jobs)
            all_jobs += jobs

    if use_seen and queue_path.exists():
        live_keys = {j["key"] for j in all_jobs}
        for j in json.loads(queue_path.read_text(encoding="utf-8")):
            if j["key"] not in live_keys:
                j["_dt"] = datetime.fromisoformat(j["posted"]).replace(tzinfo=timezone.utc)
                all_jobs.append(j)
        report["queued"] = len(all_jobs) - sum(report["ok"].values())

    cutoff = datetime.now(timezone.utc) - timedelta(days=flt.max_age_days)
    cutoff_ats = datetime.now(timezone.utc) - timedelta(days=flt.max_age_ats_days)
    seen = json.loads(seen_path.read_text(encoding="utf-8")) if seen_path.exists() else {}
    picked, dedup = [], set()
    stats = {
        "total": len(all_jobs),
        "title_rejected": 0,
        "nodate": 0,
        "stale": 0,
        "location": 0,
        "seen": 0,
        "dup": 0,
        "not_remote": 0,
        "unclear_remote": 0,
        "dead": 0,
        "unverified": 0,
    }

    for j in all_jobs:
        if not flt.title_ok(j["title"]):
            stats["title_rejected"] += 1
            continue
        if not j["_dt"]:
            stats["nodate"] += 1
            continue
        if j["_dt"] < (cutoff_ats if j["source"] in ("gh", "lever", "ashby", "huntflow", "yandex") else cutoff):
            stats["stale"] += 1
            continue
        if not flt.location_ok(j):
            stats["location"] += 1
            continue
        if j["key"] in dedup:
            stats["dup"] += 1
            continue
        dedup.add(j["key"])
        if use_seen and j["key"] in seen:
            stats["seen"] += 1
            continue
        picked.append(j)

    print(f"Проверка страниц: {len(picked)}, из них HH: {sum(j['source'] == 'hh' for j in picked)}", flush=True)

    gh = [j for j in picked if "_gh" in j]

    def gh_desc(j):
        try:
            return greenhouse_desc(*j["_gh"])
        except Exception:
            return ""

    with ThreadPoolExecutor(12) as ex:
        for j, d in zip(gh, ex.map(gh_desc, gh)):
            j["desc"] = d

    hh_ok = True
    for j in [j for j in picked if j["source"] in ("hh", "habr")]:
        if j["source"] == "hh":
            if not hh_ok:
                j["_ru_alive"] = (None, "пропущено после CAPTCHA на hh")
                continue
            time.sleep(2)
            hh_ok = ru_page(j)
        else:
            ru_page(j)
    if not hh_ok:
        report["failed"]["hh:pages"] = "CAPTCHA, проверка остановлена"

    candidates, unclear = [], []
    for j in picked:
        v, why = flt.remote_verdict(j)
        j["remote_verdict"], j["remote_evidence"] = v, why
        has_stack = not flt.primary_stack or bool(flt.primary_stack.search(j["title"] + " " + j["desc"]))
        if v == "yes" or (v == "unclear" and has_stack):
            candidates.append(j)
        else:
            stats["not_remote"] += 1

    with ThreadPoolExecutor(10) as ex:
        checks = list(ex.map(liveness, candidates))

    final = []
    for j, (alive, note) in zip(candidates, checks):
        j["alive_check"] = note
        if alive is True and j.get("_page"):
            v, why = flt.remote_verdict(j | {"desc": j["desc"] + "\n" + j["_page"]})
            if v == "unclear":
                j["remote_verdict"], j["remote_evidence"] = v, why
            if v == "no":
                stats["not_remote"] += 1
                report.setdefault("not_remote_on_page", []).append(f"{j['company']} — {j['title']}: {why}")
                continue
        if alive is True:
            if j["remote_verdict"] == "unclear":
                stats["unclear_remote"] += 1
                unclear.append(j)
            else:
                final.append(j)
        elif alive is False:
            stats["dead"] += 1
            report.setdefault("dead", []).append(f"{j['company']} — {j['title']}: {note}")
        else:
            stats["unverified"] += 1
            report.setdefault("unverified", []).append(f"{j['company']} — {j['title']}: {note}")

    for j in picked:
        j.pop("_dt", None)
        j.pop("_gh", None)
        j.pop("_page", None)
        j.pop("_ru_alive", None)

    out_path.write_text(json.dumps(final, ensure_ascii=False, indent=1), encoding="utf-8")
    unclear_path.write_text(json.dumps(unclear, ensure_ascii=False, indent=1), encoding="utf-8")
    report["stats"] = stats | {"new": len(final)}
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report["stats"], ensure_ascii=False), f"| ok: {len(report['ok'])}, сбоев: {len(report['failed'])}")
    return report


def run_collect(use_seen: bool = True, cfg: dict | None = None):
    cfg = cfg or config.load_config()
    flt = Filters(cfg)
    companies = config.load_companies()
    tasks = build_tasks(cfg, flt, companies)

    def _run(task):
        name, fn = task
        try:
            res = fn()
            if name == "hh":
                jobs, failures = res
                return name, jobs, "; ".join(failures) or None
            return name, res, None
        except Exception as e:
            return name, [], f"{type(e).__name__}: {str(e)[:120]}"

    with ThreadPoolExecutor(16) as ex:
        results = list(ex.map(_run, tasks))
    return process(results, use_seen=use_seen, cfg=cfg)
