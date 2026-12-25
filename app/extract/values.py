"""Parsing of amounts, dates and currencies. Returns None rather than guessing."""

import datetime as dt
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

SYMBOLS = {"€": "EUR", "£": "GBP", "₹": "INR", "৳": "BDT", "₩": "KRW", "₺": "TRY", "¥": "JPY", "$": "USD"}
SHARED_SYMBOLS = {"$", "¥"}  # used by several currencies, so the code is an assumption
CODES = (
    "USD EUR GBP INR BDT CAD AUD NZD SGD HKD JPY CNY CHF SEK NOK DKK PLN CZK AED SAR QAR KWD ZAR BRL MXN "
    "MYR THB IDR PHP PKR LKR NPR KRW TRY"
).split()
_CODE = re.compile(r"\b(" + "|".join(CODES) + r")\b")
_PREFIXED_DOLLAR = {"US$": "USD", "CA$": "CAD", "C$": "CAD", "A$": "AUD", "AU$": "AUD", "NZ$": "NZD", "S$": "SGD", "HK$": "HKD"}
_PREFIXED = re.compile(r"(?<![A-Z])(US|CA|C|AU|A|NZ|S|HK)\$")
_RINGGIT = re.compile(r"\bRM(?=\s?\d)|\(RM\)|\bRM\b(?=.*\bSDN\b)|\bSDN\.?\s*BHD\b", re.S)
_SYMBOL = re.compile("[" + "".join(re.escape(s) for s in SYMBOLS) + "]")

_CODES = "|".join(CODES)
_MONEY = re.compile(
    rf"^(?P<open>\()?\s*(?P<sign>[-−–])?\s*(?:(?:{_CODES}|Rs\.?|Tk\.?|RM)\s?|(?:US|CA|C|AU|A|NZ|S|HK)(?=\$))?[€£₹৳₩₺¥$]?\s*(?P<sign2>[-−–])?\s*"
    rf"(?P<num>\d[\d.,' \u00a0\u202f]*)\s*(?:[€£₹৳₩₺¥$]|{_CODES})?\s*(?P<close>\))?\s*(?P<cr>CR|-)?$"
)


def parse_amount(text: str, comma_decimal: bool = False) -> Decimal | None:
    """`comma_decimal` settles strings like 1.234, which are one thousand in some countries."""
    text = text.strip().strip("|").strip()
    m = _MONEY.match(text)
    if not m or bool(m["open"]) != bool(m["close"]):
        return None
    num = re.sub(r"[ '\u00a0\u202f]", "", m["num"]).rstrip(".,")
    comma, dot = num.rfind(","), num.rfind(".")
    if comma >= 0 and dot >= 0:
        num = num.replace(".", "").replace(",", ".") if comma > dot else num.replace(",", "")
    elif comma >= 0:
        tail = len(num) - comma - 1
        grouped = re.fullmatch(r"\d{1,3}(,\d{2,3})*,\d{3}", num)
        if num.count(",") > 1:
            if not grouped:
                return None
            num = num.replace(",", "")
        elif tail == 3 and not comma_decimal:
            num = num.replace(",", "")
        else:
            num = num.replace(",", ".")
    elif dot >= 0:
        if num.count(".") > 1:
            if not re.fullmatch(r"\d{1,3}(\.\d{3})+", num):
                return None
            num = num.replace(".", "")
        elif comma_decimal and re.fullmatch(r"\d{1,3}\.\d{3}", num):
            num = num.replace(".", "")
    try:
        value = Decimal(num)
    except InvalidOperation:
        return None
    if value >= Decimal("1e15"):
        return None
    negative = m["open"] or m["sign"] or m["sign2"] or m["cr"]
    return -value if negative else value


def uses_comma_decimal(text: str) -> bool:
    commas = len(re.findall(r"\d,\d{2}(?![\d,.])", text))
    dots = len(re.findall(r"\d\.\d{2}(?![\d,.])", text))
    return commas > dots


_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_YMD = re.compile(r"\b((?:19|20)\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_DMY = re.compile(r"(?<![\d/.-])(\d{1,2})([-/.])(\d{1,2})\2((?:19|20)\d{2}|\d{2})(?![\d/-])")
_D_MON_Y = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s.-]*{_MON}[\s.,-]*((?:19|20)\d{{2}}|\d{{2}})\b", re.I)
_MON_D_Y = re.compile(rf"\b{_MON}[\s.]*(\d{{1,2}})(?:st|nd|rd|th)?[\s,.-]+((?:19|20)\d{{2}})\b", re.I)


def _date(y: int, m: int, d: int) -> dt.date | None:
    if y < 100:
        y += 2000
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def parse_date(text: str, day_first: bool | None = None) -> tuple[dt.date | None, list[dt.date], str]:
    """Returns (date, alternatives, matched text).

    When day and month can't be told apart the date is None and both readings are returned.
    """
    if m := _YMD.search(text):
        return _date(int(m[1]), int(m[2]), int(m[3])), [], m[0]
    if m := _D_MON_Y.search(text):
        return _date(int(m[3]), _MONTHS[m[2].lower()[:3]], int(m[1])), [], m[0]
    if m := _MON_D_Y.search(text):
        return _date(int(m[3]), _MONTHS[m[1].lower()[:3]], int(m[2])), [], m[0]
    if m := _DMY.search(text):
        a, sep, b, y = int(m[1]), m[2], int(m[3]), int(m[4])
        as_day_first, as_month_first = _date(y, b, a), _date(y, a, b)
        if as_day_first and as_month_first and as_day_first != as_month_first:
            if sep == ".":
                return as_day_first, [], m[0]
            if day_first is None:
                return None, [as_day_first, as_month_first], m[0]
            return (as_day_first if day_first else as_month_first), [], m[0]
        return as_day_first or as_month_first, [], m[0]
    return None, [], ""


# Places and company forms of countries that write the day first. "Ltd" and "Inc" prove nothing.
_DAY_FIRST_COUNTRY = re.compile(
    r"\b(?:sdn\.?\s*bhd|s/b|berhad|jalan|jln|malaysia|kuala\s+lumpur|selangor|johor|penang|singapore|united\s+kingdom|england|"
    r"bangladesh|dhaka|india|pakistan|australia|new\s+zealand|ireland|deutschland|germany|france|italia|italy|spain)\b",
    re.I,
)


def infer_day_first(texts: Iterable[str]) -> bool | None:
    """Day/month order proven by other dates in the document, or by the country in the addresses."""
    day_first = month_first = us_addresses = countries = 0
    for text in texts:
        for a, _, b, _ in _DMY.findall(text):
            day_first += 31 >= int(a) > 12 >= int(b) > 0
            month_first += 31 >= int(b) > 12 >= int(a) > 0
        countries += len(_DAY_FIRST_COUNTRY.findall(text))
        us_addresses += len(re.findall(r",\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b", text))
    if day_first and not month_first:
        return True
    if month_first and not day_first:
        return False
    if not day_first and not month_first and us_addresses:
        return False
    if not day_first and not month_first and countries:
        return True
    return None


def find_currency(text: str) -> tuple[str, float, str] | None:
    """Returns (code, confidence, matched text)."""
    codes = _CODE.findall(text)
    if codes:
        best = max(set(codes), key=codes.count)
        return best, (0.97 if len(set(codes)) == 1 else 0.6), best
    if m := _RINGGIT.search(text):
        return "MYR", 0.95, m[0]
    if m := _PREFIXED.search(text):
        return _PREFIXED_DOLLAR[m[0]], 0.95, m[0]
    symbols = _SYMBOL.findall(text)
    if symbols:
        best = max(set(symbols), key=symbols.count)
        if len(set(symbols)) > 1:
            return SYMBOLS[best], 0.5, best
        return SYMBOLS[best], (0.75 if best in SHARED_SYMBOLS else 0.95), best
    return None
