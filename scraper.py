import csv
import json
import os
import re
import time
from copy import copy
from datetime import datetime
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup, Tag

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    sync_playwright = None
    PlaywrightTimeoutError = Exception
    PLAYWRIGHT_AVAILABLE = False


# ============================================================
# CONFIG
# ============================================================

INPUT_FILE = "companies.txt"
OUTPUT_DIR = "output"
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "company_contacts.csv")

REQUEST_TIMEOUT = 20
BROWSER_TIMEOUT_MS = 30000
BROWSER_WAIT_MS = 1800
DELAY_BETWEEN_URLS = 0.5

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}

EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
)

PHONE_RE = re.compile(
    r"(?<!\w)(?:\+?\d[\d\s().\-/]{5,}\d)(?!\w)"
)

UK_POSTCODE_RE = re.compile(
    r"\b(?:GIR\s?0AA|(?:[A-Z]{1,2}\d[A-Z\d]?|[A-Z]{1,2}\d{1,2})\s?\d[A-Z]{2})\b",
    re.I,
)

FIELD_ALIASES = {
    "company": {
        "company",
        "company name",
        "business",
        "business name",
        "organisation",
        "organisation name",
        "organization",
        "organization name",
        "trading name",
    },
    "email": {
        "email",
        "email address",
        "e-mail",
        "e-mail address",
    },
    "telephone": {
        "telephone",
        "telephone number",
        "phone",
        "phone number",
        "tel",
        "mobile",
        "mobile number",
        "contact number",
    },
    "contact": {
        "contact",
        "contact name",
        "contact person",
        "principal contact",
        "primary contact",
        "business contact",
        "representative",
    },
    "address": {
        "address",
        "postal address",
        "business address",
        "company address",
        "registered address",
        "office address",
    },
}

ALL_LABELS = set().union(*FIELD_ALIASES.values())

BAD_COMPANY_TITLES = {
    "home",
    "contact",
    "contact us",
    "search",
    "search results",
    "register search results",
    "watersafe register search results",
    "find a member",
    "find a plumber",
    "find a contractor",
}

STOP_SECTION_TEXT = {
    "contact member",
    "return to listing",
    "back to results",
    "back to search results",
}


# ============================================================
# BASIC HELPERS
# ============================================================

def clean_text(value):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def normalize_url(url):
    url = clean_text(url)
    if not url:
        return None
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def domain_of(url):
    try:
        return urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return ""


def is_nfrc(url):
    return domain_of(url).endswith("nfrc.co.uk")


def is_watersafe(url):
    return domain_of(url).endswith("watersafe.org.uk")


def blank_result(url):
    return {
        "company": "",
        "email": "",
        "telephone": "",
        "contact": "",
        "address": "",
        "website": url,
        "status": "",
    }


def nonempty_contact_count(result):
    return sum(
        bool(result.get(key))
        for key in ("email", "telephone", "contact", "address")
    )


def clean_company_name(name):
    name = clean_text(name)
    name = re.sub(r"^NFRC\s+", "", name, flags=re.I)
    return name.strip(" |-–—")


def looks_like_bad_company(name):
    n = clean_text(name).lower()
    if not n:
        return True
    if n in BAD_COMPANY_TITLES:
        return True
    if "search results" in n:
        return True
    if len(n) > 140:
        return True
    return False


def decode_cfemail(encoded_string):
    try:
        key = int(encoded_string[:2], 16)
        return "".join(
            chr(int(encoded_string[i:i + 2], 16) ^ key)
            for i in range(2, len(encoded_string), 2)
        )
    except Exception:
        return ""


def normalize_email(email):
    email = clean_text(email).lower()
    email = email.replace("mailto:", "").split("?")[0]
    return email if EMAIL_RE.fullmatch(email) else ""


def normalize_phone(phone):
    phone = clean_text(phone).strip(" ,;|")
    digits = re.sub(r"\D", "", phone)
    if 7 <= len(digits) <= 15:
        return phone
    return ""


def dedupe_keep_order(values):
    seen = set()
    out = []
    for value in values:
        value = clean_text(value)
        key = value.lower()
        if value and key not in seen:
            seen.add(key)
            out.append(value)
    return out


def finalize_status(result):
    count = nonempty_contact_count(result)
    company_ok = bool(result.get("company")) and not looks_like_bad_company(result["company"])

    if count == 4 and company_ok:
        result["status"] = "success"
    elif count > 0 or company_ok:
        result["status"] = "partial - some fields missing"
    else:
        result["status"] = "no contact data found"
    return result


def merge_results(primary, secondary):
    """Keep primary values; fill blanks from secondary."""
    merged = dict(primary)
    for key in ("company", "email", "telephone", "contact", "address"):
        if not merged.get(key) or (key == "company" and looks_like_bad_company(merged.get(key))):
            if secondary.get(key):
                merged[key] = secondary[key]
    merged["website"] = primary.get("website") or secondary.get("website")
    return finalize_status(merged)


# ============================================================
# HTML / TEXT HELPERS
# ============================================================

def parse_html(html):
    return BeautifulSoup(html or "", "html.parser")


def soup_without_noise(soup):
    cleaned = BeautifulSoup(str(soup), "html.parser")
    for tag in cleaned.find_all([
        "script", "style", "noscript", "svg", "canvas",
        "nav", "header", "footer", "aside"
    ]):
        tag.decompose()
    return cleaned


def text_lines(soup):
    cleaned = soup_without_noise(soup)
    raw = cleaned.get_text("\n", strip=True)
    lines = []
    for line in raw.splitlines():
        line = clean_text(line)
        if line and (not lines or lines[-1] != line):
            lines.append(line)
    return lines


def split_inline_label(line):
    """Return (field, value) for text like 'Email: x@y.com'."""
    line = clean_text(line)
    if ":" not in line:
        return None, None
    left, right = line.split(":", 1)
    label = clean_text(left).lower()
    value = clean_text(right)
    for field, aliases in FIELD_ALIASES.items():
        if label in aliases and value:
            return field, value
    return None, None


def identify_label(line):
    label = clean_text(line).lower().rstrip(":")
    for field, aliases in FIELD_ALIASES.items():
        if label in aliases:
            return field
    return None


def value_after_label(lines, field, max_lookahead=3):
    aliases = FIELD_ALIASES[field]

    for i, line in enumerate(lines):
        inline_field, inline_value = split_inline_label(line)
        if inline_field == field and inline_value:
            return inline_value

        label = clean_text(line).lower().rstrip(":")
        if label not in aliases:
            continue

        for j in range(i + 1, min(len(lines), i + 1 + max_lookahead)):
            candidate = clean_text(lines[j])
            if not candidate:
                continue
            if identify_label(candidate):
                break
            if candidate.lower() in STOP_SECTION_TEXT:
                break
            return candidate

    return ""


def address_after_label(lines):
    for i, line in enumerate(lines):
        inline_field, inline_value = split_inline_label(line)
        if inline_field == "address" and inline_value:
            return inline_value

        label = clean_text(line).lower().rstrip(":")
        if label not in FIELD_ALIASES["address"]:
            continue

        parts = []
        for j in range(i + 1, min(len(lines), i + 9)):
            candidate = clean_text(lines[j])
            if not candidate:
                continue
            if identify_label(candidate):
                break
            if candidate.lower() in STOP_SECTION_TEXT:
                break
            if len(candidate) > 180:
                break
            parts.append(candidate)
            if UK_POSTCODE_RE.search(candidate):
                # Usually the end of a UK address.
                break
        if parts:
            return ", ".join(dedupe_keep_order(parts))
    return ""


def address_near_uk_postcode(lines):
    for i, line in enumerate(lines):
        if not UK_POSTCODE_RE.search(line):
            continue
        start = max(0, i - 5)
        parts = []
        for candidate in lines[start:i + 1]:
            if identify_label(candidate):
                parts = []
                continue
            c = clean_text(candidate)
            if not c or len(c) > 120:
                continue
            if EMAIL_RE.search(c) or normalize_phone(c):
                continue
            if c.lower() in BAD_COMPANY_TITLES:
                continue
            parts.append(c)
        if parts:
            # Limit to the most likely last 6 address lines.
            return ", ".join(dedupe_keep_order(parts[-6:]))
    return ""


# ============================================================
# JSON-LD EXTRACTION
# ============================================================

def format_jsonld_address(address):
    if isinstance(address, str):
        return clean_text(address)
    if not isinstance(address, dict):
        return ""

    keys = [
        "streetAddress",
        "addressLocality",
        "addressRegion",
        "postalCode",
        "addressCountry",
    ]
    parts = [clean_text(address.get(k)) for k in keys if address.get(k)]
    return ", ".join(dedupe_keep_order(parts))


def iter_json_objects(value):
    if isinstance(value, dict):
        yield value
        for v in value.values():
            yield from iter_json_objects(v)
    elif isinstance(value, list):
        for item in value:
            yield from iter_json_objects(item)


def extract_jsonld(soup):
    result = blank_result("")
    preferred_types = {
        "Organization", "LocalBusiness", "ProfessionalService", "Corporation",
        "HomeAndConstructionBusiness", "Plumber", "RoofingContractor"
    }

    objects = []
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text(" ", strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
            objects.extend(iter_json_objects(data))
        except Exception:
            continue

    # First pass: organization/business objects.
    for obj in objects:
        obj_type = obj.get("@type")
        types = set(obj_type if isinstance(obj_type, list) else [obj_type])
        if not (types & preferred_types):
            continue

        if not result["company"] and obj.get("name"):
            result["company"] = clean_company_name(obj.get("name"))
        if not result["email"] and obj.get("email"):
            result["email"] = normalize_email(obj.get("email"))
        if not result["telephone"] and obj.get("telephone"):
            result["telephone"] = normalize_phone(str(obj.get("telephone")))
        if not result["address"] and obj.get("address"):
            result["address"] = format_jsonld_address(obj.get("address"))

        cp = obj.get("contactPoint")
        points = cp if isinstance(cp, list) else [cp]
        for point in points:
            if not isinstance(point, dict):
                continue
            if not result["email"] and point.get("email"):
                result["email"] = normalize_email(point.get("email"))
            if not result["telephone"] and point.get("telephone"):
                result["telephone"] = normalize_phone(str(point.get("telephone")))
            if not result["contact"] and point.get("name"):
                result["contact"] = clean_text(point.get("name"))

    # Second pass: Person objects can supply a contact name.
    if not result["contact"]:
        for obj in objects:
            obj_type = obj.get("@type")
            types = set(obj_type if isinstance(obj_type, list) else [obj_type])
            if "Person" in types and obj.get("name"):
                result["contact"] = clean_text(obj.get("name"))
                break

    return result


# ============================================================
# GENERIC HTML EXTRACTION
# ============================================================

def extract_company_generic(soup, lines):
    # Labelled company/business name first. This is useful for directory pages.
    labelled = value_after_label(lines, "company", max_lookahead=2)
    if labelled and not looks_like_bad_company(labelled):
        return clean_company_name(labelled)

    # Semantic/meta candidates.
    candidates = []
    for attrs in [
        {"property": "og:title"},
        {"name": "twitter:title"},
    ]:
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            candidates.append(tag.get("content"))

    h1 = soup.find("h1")
    if h1:
        candidates.append(h1.get_text(" ", strip=True))

    if soup.title:
        candidates.append(soup.title.get_text(" ", strip=True))

    for candidate in candidates:
        candidate = clean_company_name(candidate)
        # Remove common title suffixes while keeping the left-most entity name.
        for sep in (" | ", " — ", " – ", " - "):
            if sep in candidate:
                left = clean_text(candidate.split(sep, 1)[0])
                if left:
                    candidate = left
                    break
        if not looks_like_bad_company(candidate):
            return candidate

    return ""


def extract_emails_generic(soup, lines):
    candidates = []

    labelled = value_after_label(lines, "email", max_lookahead=2)
    if labelled:
        match = EMAIL_RE.search(labelled)
        if match:
            candidates.append(match.group(0).lower())

    cleaned = soup_without_noise(soup)

    for tag in cleaned.find_all(attrs={"data-cfemail": True}):
        decoded = decode_cfemail(tag.get("data-cfemail", ""))
        if EMAIL_RE.fullmatch(decoded or ""):
            candidates.append(decoded.lower())

    for a in cleaned.select('a[href^="mailto:"]'):
        email = normalize_email(a.get("href", ""))
        if email:
            candidates.append(email)

    text = cleaned.get_text(" ", strip=True)
    candidates.extend(x.lower() for x in EMAIL_RE.findall(text))

    # Avoid obvious fake placeholders.
    filtered = []
    for email in dedupe_keep_order(candidates):
        if email.endswith("@example.com") or email.startswith("example@"):
            continue
        filtered.append(email)
    return filtered


def extract_phones_generic(soup, lines):
    candidates = []

    # Labeled phone can include multiple comma-separated numbers.
    labelled = value_after_label(lines, "telephone", max_lookahead=2)
    if labelled:
        for part in re.split(r"[,;|]", labelled):
            p = normalize_phone(part)
            if p:
                candidates.append(p)
        if not candidates:
            for match in PHONE_RE.findall(labelled):
                p = normalize_phone(match)
                if p:
                    candidates.append(p)

    cleaned = soup_without_noise(soup)
    for a in cleaned.select('a[href^="tel:"]'):
        raw = a.get("href", "").replace("tel:", "", 1)
        p = normalize_phone(raw)
        if p:
            candidates.append(p)

    # If no labelled/tel numbers, fall back to visible text.
    if not candidates:
        visible = cleaned.get_text(" ", strip=True)
        for match in PHONE_RE.findall(visible):
            p = normalize_phone(match)
            if p:
                candidates.append(p)

    return dedupe_keep_order(candidates)


def extract_contact_generic(lines):
    candidate = value_after_label(lines, "contact", max_lookahead=2)
    if not candidate:
        return ""

    candidate = clean_text(candidate)
    if EMAIL_RE.search(candidate) or normalize_phone(candidate):
        return ""
    if len(candidate) > 100:
        return ""
    return candidate


def extract_address_generic(soup, lines):
    labelled = address_after_label(lines)
    if labelled:
        return labelled

    cleaned = soup_without_noise(soup)
    address_tag = cleaned.find("address")
    if address_tag:
        text = clean_text(address_tag.get_text(", ", strip=True))
        if text:
            return text

    return address_near_uk_postcode(lines)


def extract_generic_from_soup(soup, source_url):
    result = blank_result(source_url)
    lines = text_lines(soup)

    jsonld = extract_jsonld(soup)

    result["company"] = jsonld.get("company") or extract_company_generic(soup, lines)
    result["email"] = jsonld.get("email")
    result["telephone"] = jsonld.get("telephone")
    result["contact"] = jsonld.get("contact") or extract_contact_generic(lines)
    result["address"] = jsonld.get("address") or extract_address_generic(soup, lines)

    if not result["email"]:
        emails = extract_emails_generic(soup, lines)
        if emails:
            result["email"] = emails[0]

    if not result["telephone"]:
        phones = extract_phones_generic(soup, lines)
        if phones:
            # Keep up to 3 public contact numbers.
            result["telephone"] = ",".join(phones[:3])

    return finalize_status(result)


# ============================================================
# NFRC SPECIALIZED EXTRACTION (PRESERVES OLD ACCURACY)
# ============================================================

def find_nfrc_contact_heading(soup):
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        if clean_text(tag.get_text(" ", strip=True)).lower() in {
            "contact details", "contact detail", "contact information"
        }:
            return tag

    node = soup.find(string=re.compile(r"^\s*contact\s+details?\s*$", re.I))
    return node.parent if node else None


def nfrc_section_lines(contact_heading):
    lines = []
    for text_node in contact_heading.find_all_next(string=True):
        parent = text_node.parent
        if parent and parent.name in {"script", "style", "noscript"}:
            continue
        text = clean_text(text_node)
        if not text:
            continue
        if text.lower() in STOP_SECTION_TEXT:
            break
        if text.lower() == "contact details":
            continue
        if not lines or lines[-1] != text:
            lines.append(text)
    return lines


def parse_nfrc_fields(lines):
    fields = {"email": [], "telephone": [], "contact": [], "address": []}
    current = None
    for line in lines:
        label = identify_label(line)
        if label in fields:
            current = label
            continue
        if current:
            fields[current].append(clean_text(line))
    return fields


def extract_nfrc_email(contact_heading):
    emails = []
    for element in contact_heading.find_all_next():
        if not isinstance(element, Tag):
            continue
        text = clean_text(element.get_text(" ", strip=True))
        if element.name in {"a", "button"} and text.lower() in STOP_SECTION_TEXT:
            break

        encoded = element.get("data-cfemail")
        if encoded:
            decoded = decode_cfemail(encoded)
            if EMAIL_RE.fullmatch(decoded or ""):
                emails.append(decoded.lower())

        href = element.get("href", "")
        if href.startswith("mailto:"):
            email = normalize_email(href)
            if email:
                emails.append(email)

        if element.name in {"a", "span", "p", "div"}:
            emails.extend(x.lower() for x in EMAIL_RE.findall(text))

    emails = dedupe_keep_order(emails)
    return emails[0] if emails else ""


def extract_nfrc(soup, source_url):
    result = blank_result(source_url)

    h1 = soup.find("h1")
    if h1:
        result["company"] = clean_company_name(h1.get_text(" ", strip=True))
    if not result["company"]:
        result["company"] = extract_company_generic(soup, text_lines(soup))

    heading = find_nfrc_contact_heading(soup)
    if not heading:
        return extract_generic_from_soup(soup, source_url)

    lines = nfrc_section_lines(heading)
    fields = parse_nfrc_fields(lines)

    result["email"] = extract_nfrc_email(heading)
    if not result["email"]:
        for value in fields["email"]:
            m = EMAIL_RE.search(value)
            if m:
                result["email"] = m.group(0).lower()
                break

    phones = []
    for value in fields["telephone"]:
        # Preserve NFRC display formatting and multiple numbers.
        if normalize_phone(value) or len(re.sub(r"\D", "", value)) >= 7:
            phones.append(value)
    result["telephone"] = ",".join(dedupe_keep_order(phones))

    if fields["contact"]:
        result["contact"] = clean_text(fields["contact"][0])

    if fields["address"]:
        parts = []
        for value in fields["address"]:
            if value.lower() in STOP_SECTION_TEXT:
                break
            parts.append(value)
        result["address"] = ", ".join(dedupe_keep_order(parts))

    return finalize_status(result)


# ============================================================
# STATIC REQUESTS
# ============================================================

def fetch_static(url, session):
    response = session.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "").lower()
    if "html" not in content_type:
        raise ValueError(f"Not an HTML page: {content_type}")
    return response.text


# ============================================================
# PLAYWRIGHT BROWSER RENDERER
# ============================================================

class BrowserRenderer:
    def __init__(self):
        self.pw = None
        self.browser = None

    def start(self):
        if self.browser:
            return
        if not PLAYWRIGHT_AVAILABLE:
            raise RuntimeError(
                "Playwright is not installed. Install it with: "
                "python -m pip install playwright && python -m playwright install chromium"
            )
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)

    def close(self):
        if self.browser:
            self.browser.close()
            self.browser = None
        if self.pw:
            self.pw.stop()
            self.pw = None

    def _accept_cookies(self, page):
        patterns = [
            r"accept all", r"accept cookies", r"allow all", r"agree", r"i accept"
        ]
        for pattern in patterns:
            try:
                locator = page.get_by_role("button", name=re.compile(pattern, re.I)).first
                locator.click(timeout=700)
                page.wait_for_timeout(250)
                return
            except Exception:
                pass

    def render(self, url):
        self.start()
        page = self.browser.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=BROWSER_TIMEOUT_MS)
            self._accept_cookies(page)

            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass

            page.wait_for_timeout(BROWSER_WAIT_MS)

            # Trigger lazy-loaded sections.
            try:
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(700)
                page.evaluate("window.scrollTo(0, 0)")
            except Exception:
                pass

            documents = []
            seen = set()

            # Main page plus every accessible iframe/frame.
            for frame in page.frames:
                try:
                    html = frame.content()
                    frame_url = frame.url or url
                    key = (frame_url, len(html))
                    if html and key not in seen:
                        seen.add(key)
                        documents.append((frame_url, html))
                except Exception:
                    continue

            if not documents:
                documents.append((url, page.content()))

            return documents
        finally:
            page.close()


# ============================================================
# RANK / MERGE MULTIPLE DOCUMENTS (MAIN PAGE + IFRAMES)
# ============================================================

def result_score(result, source_url):
    score = 0
    if result.get("company") and not looks_like_bad_company(result["company"]):
        score += 4
    if result.get("email"):
        score += 4
    if result.get("telephone"):
        score += 3
    if result.get("contact"):
        score += 2
    if result.get("address"):
        score += 3

    # Prefer documents/frames on the same site but do not require it.
    if domain_of(result.get("website", "")) == domain_of(source_url):
        score += 1
    return score


def extract_from_documents(documents, source_url):
    candidates = []
    for doc_url, html in documents:
        soup = parse_html(html)
        if is_nfrc(source_url):
            result = extract_nfrc(soup, source_url)
        else:
            result = extract_generic_from_soup(soup, source_url)
        # Store document URL only temporarily for scoring.
        temp = dict(result)
        temp["website"] = doc_url
        candidates.append((result_score(temp, source_url), result))

    if not candidates:
        return finalize_status(blank_result(source_url))

    candidates.sort(key=lambda item: item[0], reverse=True)
    best = candidates[0][1]

    # Fill missing fields from other frames/documents.
    for _, other in candidates[1:]:
        best = merge_results(best, other)

    best["website"] = source_url
    return finalize_status(best)


# ============================================================
# SCRAPE ONE URL
# ============================================================

def scrape_one(url, session, browser_renderer):
    static_result = blank_result(url)
    static_error = ""

    try:
        html = fetch_static(url, session)
        soup = parse_html(html)
        if is_nfrc(url):
            static_result = extract_nfrc(soup, url)
        else:
            static_result = extract_generic_from_soup(soup, url)
    except Exception as exc:
        static_error = str(exc)

    # NFRC: keep the known-good parser when it already succeeds.
    if is_nfrc(url) and static_result.get("status") == "success":
        return static_result, "requests/NFRC"

    # WaterSafe is dynamic: always try the rendered browser DOM/iframes.
    # Generic sites fall back to browser when static HTML is incomplete.
    should_use_browser = (
        is_watersafe(url)
        or nonempty_contact_count(static_result) < 3
        or looks_like_bad_company(static_result.get("company"))
    )

    if should_use_browser:
        try:
            documents = browser_renderer.render(url)
            browser_result = extract_from_documents(documents, url)

            # For WaterSafe, prefer rendered result; for others, merge both.
            if is_watersafe(url):
                final = merge_results(browser_result, static_result)
            else:
                # Pick whichever has more useful contact fields as primary.
                if nonempty_contact_count(browser_result) >= nonempty_contact_count(static_result):
                    final = merge_results(browser_result, static_result)
                else:
                    final = merge_results(static_result, browser_result)

            return final, "browser/Playwright"
        except Exception as exc:
            if nonempty_contact_count(static_result) > 0 or static_result.get("company"):
                static_result = finalize_status(static_result)
                if static_result["status"] == "no contact data found":
                    static_result["status"] = f"browser failed: {exc}"
                return static_result, "requests only"

            failed = blank_result(url)
            reason = f"static failed: {static_error}; browser failed: {exc}" if static_error else f"browser failed: {exc}"
            failed["status"] = reason
            return failed, "failed"

    return finalize_status(static_result), "requests/generic"


# ============================================================
# INPUT / OUTPUT
# ============================================================

def load_companies():
    if not os.path.exists(INPUT_FILE):
        print(f"ERROR: {INPUT_FILE} not found.")
        return []

    urls = []
    with open(INPUT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            url = normalize_url(line)
            if url:
                urls.append(url)
    return list(dict.fromkeys(urls))


def write_csv(path, results):
    fieldnames = [
        "company",
        "email",
        "telephone",
        "contact",
        "address",
        "website",
        "status",
    ]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)


def save_results(results):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    try:
        write_csv(OUTPUT_FILE, results)
        return OUTPUT_FILE
    except PermissionError:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = os.path.join(OUTPUT_DIR, f"company_contacts_{timestamp}.csv")
        print("\nWARNING: company_contacts.csv is open/locked (often Excel).")
        print("Your data will not be lost; saving to a new timestamped CSV.")
        write_csv(backup, results)
        return backup


def print_result(result, method):
    print(f"Method    : {method}")
    print(f"Company   : {result.get('company') or 'NOT FOUND'}")
    print(f"Email     : {result.get('email') or 'NOT FOUND'}")
    print(f"Telephone : {result.get('telephone') or 'NOT FOUND'}")
    print(f"Contact   : {result.get('contact') or 'NOT FOUND'}")
    print(f"Address   : {result.get('address') or 'NOT FOUND'}")
    print(f"Status    : {result.get('status')}")


# ============================================================
# MAIN
# ============================================================

def main():
    print("=" * 72)
    print("UNIVERSAL COMPANY CONTACT SCRAPER")
    print("Static HTML + NFRC parser + Playwright dynamic-browser fallback")
    print("=" * 72)

    urls = load_companies()
    if not urls:
        print("No URLs found inside companies.txt")
        return

    print(f"\nTotal links: {len(urls)}")

    session = requests.Session()
    browser = BrowserRenderer()
    results = []
    success = partial = failed = 0

    try:
        for index, url in enumerate(urls, start=1):
            print("\n" + "-" * 72)
            print(f"[{index}/{len(urls)}] Scraping:")
            print(url)
            print()

            result, method = scrape_one(url, session, browser)
            results.append(result)
            print_result(result, method)

            if result.get("status") == "success":
                success += 1
            elif str(result.get("status", "")).startswith("partial"):
                partial += 1
            else:
                failed += 1

            if index < len(urls):
                time.sleep(DELAY_BETWEEN_URLS)
    finally:
        browser.close()
        session.close()

    saved = save_results(results)

    print("\n" + "=" * 72)
    print("SCRAPING COMPLETE")
    print("=" * 72)
    print(f"Total processed : {len(results)}")
    print(f"Success         : {success}")
    print(f"Partial         : {partial}")
    print(f"Failed          : {failed}")
    print(f"CSV saved to    : {saved}")
    print("=" * 72)


if __name__ == "__main__":
    main()