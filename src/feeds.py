"""Публичные источники вакансий и единый формат записи."""
import html
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser

UA = "Mozilla/5.0 (compatible; job-hunt-digest/1.0)"
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def get(url: str, as_json: bool = True, timeout: int = 25, user_agent: str = UA):
    req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "*/*"})
    try:
        response = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if not isinstance(e.reason, socket.gaierror):
            raise
        time.sleep(1)
        response = urllib.request.urlopen(req, timeout=timeout)
    with response:
        data = response.read()
    return json.loads(data) if as_json else data


def strip_html(s: str | None) -> str:
    s = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", s or "")
    s = html.unescape(s)
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def to_dt(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc)
        v = str(v).replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            from email.utils import parsedate_to_datetime
            return parsedate_to_datetime(v)
    except Exception:
        return None


def job(source, key, company, title, location, url, posted=None, salary="", desc="", remote=None):
    dt = to_dt(posted)
    if dt and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return {
        "key": f"{source}:{key}",
        "source": source,
        "company": (company or "").strip(),
        "title": (title or "").strip(),
        "location": (location or "").strip(),
        "remote": remote,
        "url": url,
        "posted": dt.date().isoformat() if dt else "",
        "_dt": dt,
        "salary": salary or "",
        "desc": strip_html(desc)[:6000],
    }


class Section(HTMLParser):
    """Читает ровно один HTML-элемент, включая вложенные элементы того же тега."""

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.tag = ""
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if not self.depth:
            self.tag = tag
        if tag == self.tag:
            self.depth += 1
        if tag in ("p", "br", "li", "div", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == self.tag:
            self.depth -= 1
            if not self.depth:
                raise StopIteration

    def handle_data(self, text):
        self.parts.append(text)


def section(body: str, marker: str) -> str:
    pos = body.find(marker)
    if pos < 0:
        return ""
    parser = Section()
    try:
        parser.feed(body[body.rfind("<", 0, pos + 1):])
    except StopIteration:
        return "\n".join(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())
    return ""


def page(url: str) -> str:
    return get(url, as_json=False).decode("utf-8", "replace")


def salary(low, high, currency, period="") -> str:
    if not (low or high):
        return ""
    fields = [f"от {low}" if low else "", f"до {high}" if high else "", currency, period]
    return " ".join(str(x) for x in fields if x)


def hh_search(query: str, remote_only: bool = True):
    params = {"text": query, "order_by": "publication_time"}
    if remote_only:
        params["work_format"] = "REMOTE"
    body = html.unescape(page("https://hh.ru/search/vacancy?" + urllib.parse.urlencode(params)))
    if "/captcha" in body and '"vacancySearchResult":' not in body:
        raise RuntimeError("hh CAPTCHA")
    data = json.JSONDecoder().raw_decode(body.split('"vacancySearchResult":', 1)[1])[0]
    out = []
    for j in data["vacancies"]:
        pay = j.get("compensation") or {}
        key = j["vacancyId"]
        out.append(
            job(
                "hh",
                key,
                j["company"]["name"],
                j["name"],
                j["area"]["name"],
                f"https://hh.ru/vacancy/{key}",
                j["publicationTime"]["$"],
                salary(pay.get("from"), pay.get("to"), pay.get("currencyCode"), pay.get("mode")),
                remote=True if remote_only else None,
            )
        )
    return out


def getmatch(
    slug_include: str = r"front-?end|full-?stack|react|typescript|node-js|interfeysov",
    slug_exclude: str = r"\bqa\b|junior|react-native",
    remote_only: bool = True,
):
    sitemap = page("https://getmatch.ru/sitemap.xml")
    links = re.findall(r"<loc>(https://getmatch\.ru/vacancies/(\d+)-([^<]+))</loc>", sitemap)
    if not links:
        raise ValueError("empty Getmatch sitemap")
    inc_rx = re.compile(slug_include, re.I) if slug_include else None
    exc_rx = re.compile(slug_exclude, re.I) if slug_exclude else None
    candidates = [
        row
        for row in links
        if (not inc_rx or inc_rx.search(row[2])) and (not exc_rx or not exc_rx.search(row[2]))
    ]
    out = []
    for url, key, _ in sorted(candidates, key=lambda row: int(row[1]), reverse=True)[:20]:
        try:
            body = page(url)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        chunks = re.findall(r"self\.__next_f\.push\((\[.*?\])\)</script>", body, re.S)
        data = next((json.loads(c)[1] for c in chunks if "initialVacancy" in c), "")
        if '"initialVacancy":' not in data:
            raise ValueError("missing Getmatch vacancy")
        j = json.JSONDecoder().raw_decode(data.split('"initialVacancy":', 1)[1])[0]
        if not j or not j["is_active"]:
            continue
        loc_items = j.get("location_items") or []
        if remote_only:
            locs = [l["label"] for l in loc_items if l["format"] == "remote" and not l["exclude"]]
            if not locs:
                continue
            is_remote = True
        else:
            locs = [l["label"] for l in loc_items if not l["exclude"]]
            is_remote = any(l["format"] == "remote" and not l["exclude"] for l in loc_items)
        desc = section(body, 'class="b-vacancy-description') or strip_html(j.get("offer_description"))
        notes = [l["label"] for l in loc_items if l["exclude"]]
        if notes:
            desc = "Исключены: " + ", ".join(notes) + "\n" + desc
        pay = (
            ""
            if j["salary_hidden"]
            else salary(j["salary_display_from"], j["salary_display_to"], j["salary_currency"])
        )
        out.append(
            job(
                "getmatch",
                key,
                j["company"]["name"] or "Компания скрыта",
                j["position"],
                ", ".join(locs),
                url,
                j["published_at"],
                pay,
                desc,
                is_remote,
            )
        )
    return out


def telegram(
    channel: str,
    title_pattern: str = r"front[- ]?end|фронт[еэ]нд|full[- ]?stack|react|typescript|node\.js|разработчик интерфейсов",
    remote_only: bool = True,
):
    body = page("https://t.me/s/" + channel)
    posts = re.split(r'data-post="([\w]+/\d+)"', body)
    if len(posts) == 1:
        raise ValueError("no public posts")
    title_rx = re.compile(title_pattern, re.I) if title_pattern else None
    out = []
    for key, block in zip(posts[1::2], posts[2::2]):
        date = re.search(r'<time[^>]+datetime="([^"]+)"', block)
        desc = section(block, 'js-message_text"')
        if not date:
            continue
        is_remote = bool(re.search(r"удал[её]н|remote|дистанцион", desc, re.I))
        if remote_only and not is_remote:
            continue
        lines = [line for line in desc.splitlines() if not line.startswith("#")]
        if not lines or re.search(r"вакансии прошедшей|ищу работу|дайджест|вакансий за", desc[:100], re.I):
            continue
        if title_rx:
            pos = next((i for i, s in enumerate(lines[:5]) if title_rx.search(s)), None)
            if pos is None:
                continue
        else:
            pos = 0
        company = re.search(r"компания:\s*([^\n]+)", desc, re.I)
        name = company[1] if company else (lines[0] if pos == 1 and len(lines[0]) < 60 else "@" + key)
        out.append(
            job(
                "telegram",
                key,
                name,
                lines[pos][:130],
                "Remote" if is_remote else "",
                "https://t.me/s/" + key,
                date[1],
                desc=desc,
                remote=is_remote,
            )
        )
    return out


def postings(body: str):
    for chunk in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', body, re.S):
        try:
            data = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        for j in data if isinstance(data, list) else [data]:
            if isinstance(j, dict) and j.get("@type") == "JobPosting":
                yield j


def djinni(keyword: str = "JavaScript", remote_only: bool = True):
    params = {"primary_keyword": keyword}
    if remote_only:
        params["employment"] = "remote"
    body = page("https://djinni.co/jobs/?" + urllib.parse.urlencode(params))
    out = []
    for j in postings(body):
        is_remote = j.get("jobLocationType") == "TELECOMMUTE"
        if remote_only and not is_remote:
            continue
        loc = (j.get("applicantLocationRequirements") or {}).get("address") or {}
        base = j.get("baseSalary") or {}
        pay = base.get("value") or {}
        out.append(
            job(
                "djinni",
                j["identifier"],
                j["hiringOrganization"]["name"],
                j["title"],
                loc.get("addressCountry") or loc.get("addressRegion") or ("Remote" if is_remote else ""),
                j["url"],
                j["datePosted"],
                salary(pay.get("minValue"), pay.get("maxValue"), base.get("currency"), pay.get("unitText")),
                j["description"],
                is_remote,
            )
        )
    return out


def next_data(url: str):
    data = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page(url), re.S)
    if not data:
        raise ValueError("no job data")
    return json.loads(data[1])["props"]["pageProps"]


def rocketship(slug: str = "frontend-developer"):
    out = []
    for j in next_data(f"https://www.remoterocketship.com/jobs/{slug}/")["initialJobOpenings"]:
        if j["dateDeleted"] or j["locationType"] != "remote" or not (j["url"] or "").startswith("https://"):
            continue
        desc = " ".join(
            str(j.get(k) or "")
            for k in ("twoLineJobDescriptionSummary", "techStack", "roleDescription", "roleRequirements")
        )
        out.append(
            job(
                "rocketship",
                j["id"],
                j["company"]["name"],
                j["roleTitle"],
                j["location"],
                j["url"],
                j["created_at"],
                str(j["salaryRange"] or ""),
                desc,
                True,
            )
        )
    return out


def wellfound(role: str, remote_only: bool = True):
    data = next_data("https://wellfound.com/role/r/" + role)["apolloState"]["data"]
    out = []
    for company in data.values():
        if company.get("__typename") != "StartupResult":
            continue
        for ref in company["highlightedJobListings"]:
            j = data[ref["__ref"]]
            is_remote = bool(j.get("remote")) and (j.get("remoteConfig") or {}).get("kind") != "ONSITE"
            if remote_only and not is_remote:
                continue
            loc = ", ".join(j.get("acceptedRemoteLocationNames") or []) or ("Remote" if is_remote else "")
            out.append(
                job(
                    "wellfound",
                    j["id"],
                    company["name"],
                    j["title"],
                    loc,
                    f"https://wellfound.com/jobs/{j['id']}-{j['slug']}",
                    j["liveStartAt"],
                    j["compensation"],
                    remote=is_remote,
                )
            )
    return out


def linkedin(keywords: str = "React", location: str = "EMEA", remote_only: bool = True):
    params = {"keywords": keywords, "location": location, "f_TPR": "r86400"}
    if remote_only:
        params["f_WT"] = "2"
    body = page("https://www.linkedin.com/jobs/search/?" + urllib.parse.urlencode(params))
    cards = re.split(r'data-entity-urn="urn:li:jobPosting:(\d+)"', body)
    if len(cards) == 1:
        raise ValueError("public job cards unavailable")
    out = []
    for key, card in zip(cards[1::2], cards[2::2]):
        date = re.search(r'datetime="([^"]+)"', card)
        out.append(
            job(
                "linkedin",
                key,
                section(card, "base-search-card__subtitle"),
                section(card, "base-search-card__title"),
                section(card, "job-search-card__location"),
                "https://www.linkedin.com/jobs/view/" + key,
                date[1] if date else None,
                remote=True if remote_only else None,
            )
        )
    return out


def careers(
    company: str,
    yandex_professions: list[str] | None = None,
    huntflow_slug_include: str = r"front|full-?stack|react|node|typescript|interfeys|software|produktov.y-razrabotchik",
):
    if company == "huntflow":
        base = "https://huntflow.ru"
        index = page(base + "/career/")
        paths = re.findall(r'href="(/career/vacancy/[^"]+)"', index)
    else:
        base = "https://yandex.ru"
        profs = yandex_professions or ["frontend-developer", "full-stack-developer"]
        qs = "&".join(f"profession={urllib.parse.quote(p)}" for p in profs)
        index = page(f"{base}/jobs/vacancies?{qs}")
        paths = re.findall(r'href="(/jobs/vacancies/[^"?]+-[0-9]+)"', index)
    if not paths:
        raise ValueError("no career links")
    hf_rx = re.compile(huntflow_slug_include, re.I) if huntflow_slug_include else None
    out = []
    for path in dict.fromkeys(paths):
        if company == "huntflow" and hf_rx and not hf_rx.search(path):
            continue
        body = page(base + path)
        if "Вакансия в архиве" in body:
            continue
        j = next(postings(body), {})
        title = j.get("title") or section(body, "<h1") or path.split("/")[-1]
        desc = j.get("description") or section(body, "<main") or strip_html(body)
        date = re.search(r'<time[^>]*datetime="([^"]+)"', body)
        remote = j.get("jobLocationType") == "TELECOMMUTE" or bool(
            re.search(r"удал[её]нн|remote work", strip_html(body), re.I)
        )
        out.append(
            job(
                company,
                path,
                company,
                title,
                "Remote" if remote else "Office",
                base + path,
                j.get("datePosted") or (date[1] if date else None),
                desc=desc,
                remote=remote,
            )
        )
    return out
