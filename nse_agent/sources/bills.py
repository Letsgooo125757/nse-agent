"""Bills before Parliament, from Parliament Watch (Mzalendo's bill tracker).

Why this source: the National Assembly's own tracker is a PDF whose table text
comes out scrambled, while each Mzalendo bill page states the bill number,
sponsor, current status, the dated stages and (usually) the full bill text in
plain text. The parsers below work on the page's *text* and its labels
("Current status:", "Sponsor", stage names), not on CSS classes, so a change of
layout doesn't break them, only a change of wording would.

Run `nse-agent check-bills` to test the live site without saving anything.
If the site changes or is unreachable, `nse-agent import-bills FILE` loads the
same fields from a spreadsheet.

Be polite: a listing page or two, then one request per new or still-moving bill,
with a pause between requests.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..models import BillRecord
from .base import SourceError, fetch

SOURCE = "mzalendo"
BILL_STATUSES = ("introduced", "first_reading", "committee", "second_reading", "third_reading",
                 "assented", "lapsed", "withdrawn", "rejected", "unknown")
# Statuses after which a bill no longer moves; these are not re-fetched.
TERMINAL = ("assented", "lapsed", "withdrawn", "rejected")
MAX_TEXT_CHARS = 400_000

_HOUSES = {"na": "national_assembly", "national assembly": "national_assembly",
           "senate": "senate", "se": "senate", "sen": "senate"}
_REF_RE = re.compile(r"/legislative-trends/bills/(na|senate|sen|se)/(\d+)/?(?:[?#].*)?$", re.I)
_BILLNO_RE = re.compile(r"(National Assembly|Senate)\s+Bill\s+No\.?\s*(\d+)\s+of\s+(\d{4})", re.I)
_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})")
_STAGE_RE = re.compile(
    r"(First Reading|Second Reading|Committee of the Whole(?: House)?|Third Reading|"
    r"Presidential Assent|Assent)\s*[:\-–]?\s*(\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4})", re.I)
_TEXT_START = re.compile(r"read the full text", re.I)
_TEXT_END = re.compile(r"share your views|follow this bill", re.I)


# ---------------------------------------------------------------- small parsers


def parse_text_date(text: str | None) -> date | None:
    """'23 Jun 2026' or '23 June 2026' -> date; None when there is no date in the text."""
    m = _DATE_RE.search(text or "")
    if not m:
        return None
    d, mon, y = m.groups()
    for fmt, month in (("%d %b %Y", mon[:3]), ("%d %B %Y", mon)):
        try:
            return datetime.strptime(f"{d} {month} {y}", fmt).date()
        except ValueError:
            continue
    return None


def normalise_status(text: str | None) -> str:
    """Map the tracker's wording to one of BILL_STATUSES. Latest stage wins."""
    t = (text or "").lower()
    if any(k in t for k in ("signed into law", "assent", "enacted", "became law", "act of parliament")):
        return "assented"
    if "lapsed" in t:
        return "lapsed"
    if "withdrawn" in t or "withdrew" in t:
        return "withdrawn"
    if any(k in t for k in ("rejected", "defeated", "negatived", "dropped")):
        return "rejected"
    if "third reading" in t:
        return "third_reading"
    if "committee of the whole" in t:
        return "committee"
    if "second reading" in t:
        return "second_reading"
    if "committee" in t:
        return "committee"
    if "first reading" in t:
        return "first_reading"
    if any(k in t for k in ("introduced", "published", "gazett", "tabled")):
        return "introduced"
    return "unknown"


def _stage_name(raw: str) -> str:
    low = raw.lower()
    if low.startswith("committee"):
        return "Committee of the Whole House"
    if "assent" in low:
        return "Presidential Assent"
    return raw.title()


def _text_lines(soup: BeautifulSoup) -> list[str]:
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return [ln.strip() for ln in soup.get_text("\n").splitlines() if ln.strip()]


# ---------------------------------------------------------------- listing and bill pages


def parse_listing(html: bytes | str, base_url: str) -> list[tuple[str, str, str]]:
    """Bill links on a listing page -> [(ref, absolute url, title)], in page order, no repeats."""
    soup = BeautifulSoup(html, "html.parser")
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        m = _REF_RE.search(a["href"])
        if not m:
            continue
        ref = f"{m.group(1).lower()}/{m.group(2)}"
        if ref in seen:
            continue
        seen.add(ref)
        out.append((ref, urljoin(base_url + "/", a["href"]), " ".join(a.get_text(" ").split())))
    return out


def parse_bill_page(html: bytes | str, ref: str, url: str) -> BillRecord:
    """One bill page -> BillRecord. Raises SourceError if it doesn't look like a bill page."""
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    title = " ".join(h1.get_text(" ").split()) if h1 else ""
    if not title and soup.title:
        title = soup.title.get_text(" ").split("—")[0].split("|")[0].strip()
    pdf_url = None
    for a in soup.find_all("a", href=True):
        if a["href"].lower().split("?")[0].endswith(".pdf"):
            pdf_url = urljoin(url, a["href"])
            break
    lines = _text_lines(soup)
    flat = "\n".join(lines)
    if not title or "bill" not in title.lower():
        raise SourceError(f"{ref}: page has no bill title (layout changed?)")

    house = _HOUSES.get(ref.split("/")[0], "unknown")
    bill_no, year = None, None
    m = _BILLNO_RE.search(flat)
    if m:
        house = _HOUSES[m.group(1).lower()]
        bill_no = f"{m.group(1).title()} Bill No. {m.group(2)} of {m.group(3)}"
        year = int(m.group(3))
    if year is None:
        ym = re.search(r"\b(20\d{2})\b", title)
        year = int(ym.group(1)) if ym else None

    sponsor = None
    for i, ln in enumerate(lines[:-1]):
        if ln.lower().rstrip(":") == "sponsor":
            sponsor = lines[i + 1]
            break

    status_text = ""
    sm = re.search(r"Current status:?\s*\n?\s*([^\n]+)", flat, re.I)
    if sm:
        status_text = sm.group(1).strip()
    stages: list[tuple[str, date | None]] = []
    seen_stage: set[str] = set()
    for sname, sdate in _STAGE_RE.findall(re.sub(r"[ \t]*\n[ \t]*", " ", flat)):
        name = _stage_name(sname)
        if name not in seen_stage:
            seen_stage.add(name)
            stages.append((name, parse_text_date(sdate)))
    status = normalise_status(status_text)
    status_date = parse_text_date(status_text)
    if status == "unknown" and stages:  # no status line: fall back to the latest dated stage
        latest = max((s for s in stages if s[1]), key=lambda s: s[1], default=None)
        if latest:
            status, status_date = normalise_status(latest[0]), latest[1]
    if status_date is None and stages and status not in ("lapsed", "withdrawn", "rejected", "unknown"):
        status_date = max((d for _, d in stages if d), default=None)
    im = re.search(r"Introduced:?\s*\n?\s*(\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4})", flat, re.I)

    text = None
    start = next((i for i, ln in enumerate(lines) if _TEXT_START.search(ln)), None)
    if start is not None:
        end = next((i for i in range(start + 1, len(lines)) if _TEXT_END.search(lines[i])), len(lines))
        body = "\n".join(lines[start + 1:end]).strip()
        text = body[:MAX_TEXT_CHARS] or None

    return BillRecord(source=SOURCE, source_ref=ref, title=title, house=house, bill_no=bill_no, year=year,
                      sponsor=sponsor, status=status, status_date=status_date,
                      introduced_date=parse_text_date(im.group(1)) if im else None,
                      stages=tuple(stages), source_url=url, pdf_url=pdf_url, text=text)


# ---------------------------------------------------------------- network


def listing_url(base_url: str, page: int) -> str:
    return f"{base_url}/legislative-trends/bills/?page={page}"


def fetch_listing(base_url: str, *, pages: int = 3, delay: float = 1.0) -> list[tuple[str, str, str]]:
    """Bill links from the first `pages` listing pages (newest first on the site)."""
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for page in range(1, pages + 1):
        try:
            items = parse_listing(fetch(listing_url(base_url, page)), base_url)
        except SourceError:
            if page == 1:
                raise
            break
        new = [i for i in items if i[0] not in seen]
        if not new:
            break
        seen.update(i[0] for i in new)
        found += new
        if page < pages:
            time.sleep(delay)
    if not found:
        raise SourceError("no bill links found on the listing page (has the site's layout changed?)")
    return found


def fetch_bill(ref: str, url: str) -> BillRecord:
    return parse_bill_page(fetch(url), ref, url)


def fetch_bills(base_url: str, *, pages: int = 3, delay: float = 1.0, skip: set[str] | frozenset[str] = frozenset(),
                max_detail: int = 40) -> tuple[list[BillRecord], list[str]]:
    """Listing, then each bill page not in `skip`. Returns (bills, warnings).

    A bill page that fails or doesn't parse becomes a warning; the rest still load.
    """
    warnings: list[str] = []
    listing = fetch_listing(base_url, pages=pages, delay=delay)
    todo = [(ref, url) for ref, url, _ in listing if ref not in skip]
    if len(todo) > max_detail:
        warnings.append(f"{len(todo) - max_detail} more bills left for the next run (limit {max_detail} per run)")
        todo = todo[:max_detail]
    out: list[BillRecord] = []
    for i, (ref, url) in enumerate(todo):
        try:
            out.append(fetch_bill(ref, url))
        except SourceError as exc:
            warnings.append(f"{ref}: {exc}")
        if i < len(todo) - 1:
            time.sleep(delay)
    return out, warnings
