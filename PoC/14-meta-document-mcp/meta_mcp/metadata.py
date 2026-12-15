"""Template-specific field definitions and exact citations, independent of the UI."""

import re

from .evidence import CELL, DAY, PERIOD, clean, extract, fact, plausible
from .package import SLOT, DocumentError

MAX_FIELDS = 40
MAX_SPANS = 120
# Only near-equivalent labels are pooled. Course titles and periods remain distinct.
GROUPS = {
    "행사명": ("행사명칭", "명칭"),
    "행사일시": ("개최일", "행사일", "개최일시", "일시", "일자"),
    "행사장소": ("개최장소", "장소", "회의장"),
    "과정명": ("교육명", "교육과정명"),
    "교육기간": ("과정기간", "운영기간", "기간"),
    "교육대상": ("참여대상", "대상", "수강대상"),
    "사업명": ("사업명칭",),
    "주관부서": ("담당부서", "소관부서"),
    "담당자": ("담당자명",),
    "예산": ("사업비", "총사업비", "예산액"),
    "참여인원": ("모집인원", "인원", "참가인원"),
}
SEMANTIC = {
    "name": "행사명",
    "date": "행사일시",
    "place": "행사장소",
    "period": "교육기간",
    "course": "과정명",
}
NAMED = re.compile(
    r"^\s*(?:[○□■●※·•◦*-]\s*)?(?:[(（\[]([^()（）\[\]]{1,40})[)）\]]|([\w][\w /().-]{0,39}?)\s*[：:])\s*(?=\S)"
)
NOUN = re.compile(r"^(?:[○□■●·•◦*-]\s*)?([\w]{2,20}?)(?:은|는)\s+")
CELL_NAME = re.compile(r"^[\w][\w .()/-]{0,39}$")
AMOUNT = re.compile(
    r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?:\.\d+)?\s*[천만억조]?\s*원|(?<![\d,.])\d+(?:\.\d+)?\s*[천만억조]?\s*원"
)
PEOPLE = re.compile(r"(?<![\d,])\d+(?:,\d{3})*\s*명(?!칭)")
TITLE = re.compile(
    r"[‘“「『〈《]([^‘’“”「」『』〈〉《》\n]{2,80})[’”」』〉》]\s*(?:을|를)?\s*(?:개최|진행|운영|추진|실시)"
)
VENUE = re.compile(
    r"([가-힣A-Za-z0-9·]{2,25}(?:원|센터|회관|청|관|호텔|대학|학교|공원|도서관)(?:\s+[\w]{1,15}(?:실|홀|관|층|장)){0,3})에서"
)


def normalized(label):
    return re.sub(r"\s+", "", label).casefold()


def canonical(label):
    label = normalized(label)
    return next((k for k, names in GROUPS.items() if label in (k, *names)), label)


def defaults(label):
    tag = canonical(label)
    kind = "text"
    if tag == "행사일시" or label.endswith(("기준일", "개최일", "작성일", "마감일")):
        kind = "date"
    elif tag == "행사장소":
        kind = "place"
    elif tag in ("예산", "참여인원"):
        kind = "number"
    return {
        "label": label,
        "kind": kind,
        "limit": 100,
        "required": True,
        "aliases": [],
        "instruction": {
            "date": "하루의 날짜를 연·월·일로 확인하세요.",
            "place": "시설명과 회의실을 확인하세요.",
            "number": "수치와 단위를 원문에서 대조하세요.",
        }.get(kind, f"원문에서 {label} 항목의 정확한 표현을 확인하세요."),
    }


def check_rules(rules):
    if not isinstance(rules, dict) or not 1 <= len(rules) <= MAX_FIELDS:
        raise DocumentError("INVALID_VALUE", "변수를 1개부터 40개까지 지정하세요.")
    labels = set()
    for key, r in rules.items():
        if (
            not re.fullmatch(r"f[a-zA-Z0-9_-]{1,39}", key)
            or not isinstance(r, dict)
            or set(r) != set(defaults("필드"))
        ):
            raise DocumentError("INVALID_VALUE", "변수의 이름과 작성 조건을 확인하세요.")
        label = clean(r["label"], 80, "변수명은 80자까지 작성하세요.")
        if (
            not SLOT.fullmatch("{" + label + "}")
            or label != label.strip()
            or normalized(label) in labels
        ):
            raise DocumentError(
                "INVALID_VALUE", "변수명이 잘못되었거나 중복됩니다. 동일한 변수는 연결하세요."
            )
        labels.add(normalized(label))
        clean(r["instruction"], 250, "상세조건을 250자 이내로 입력하세요.")
        if (
            type(r["limit"]) is not int
            or not 1 <= r["limit"] <= 500
            or type(r["required"]) is not bool
            or r["kind"] not in ("text", "date", "place", "number")
            or not isinstance(r["aliases"], list)
            or len(r["aliases"]) > 6
        ):
            raise DocumentError(
                "INVALID_VALUE", "항목 유형, 글자 수(1~500)와 별칭(최대 6개)을 확인하세요."
            )
        for alias in r["aliases"]:
            clean(alias, 50, "자료의 다른 이름은 각 50자까지 입력하세요.")
    return rules


def fits(rule, value):
    return plausible(rule["kind"], value) and (rule["kind"] != "number" or bool(re.search(r"\d", value)))


def trimmed(text):
    # Keep periods in dates and decimals. Strip sentence endings only at a boundary.
    text = re.split(
        r"(?:이다|입니다|으로\s+확정|로\s+확정)(?:[.。](?:\s|$)|$)|[;；\n]|[。](?=\s|$)", text, 1
    )[0]
    return text.rstrip(" \t,，")


def label_spans(lines):
    """Explicit values in paragraphs and adjacent single-paragraph table cells."""
    cells = {p["block"]: p["text"] for p in lines}
    for p in lines:
        if p.get("locked"):
            continue
        text = p["text"]
        m = NAMED.match(text) or NOUN.match(text)
        if m:
            label = next(x for x in m.groups() if x).strip()
            start = m.end()
        else:
            cell = CELL.fullmatch(p["block"])
            if not cell or int(cell[2]) == 0:
                continue
            label = cells.get(f"{cell[1]}/c{int(cell[2]) - 1}/p0", "").strip(" \t:：()")
            start = len(text) - len(text.lstrip())
        if not CELL_NAME.fullmatch(label):
            continue
        val = trimmed(text[start:])
        if val:
            yield p, label, start, start + len(val)


def in_prose(lines, tags):
    """Conservative fallbacks. Keep multiple competing mentions for human review."""
    for p in lines:
        text = p["text"]
        if "행사일시" in tags and re.search(r"개최|열린다|행사|진행한다|실시한다", text):
            days = list(DAY.finditer(text))
            if len(days) == 1 and not re.search(r"부터|까지|기간|접수|신청|마감|[~∼～–—]", text):
                m = days[0]
                if not PERIOD.match(text[m.end() :]):
                    yield p, *m.span()
        if "행사장소" in tags:
            for m in VENUE.finditer(text):
                yield p, *m.span(1)
        if tags.intersection(("행사명", "사업명", "과정명")):
            for m in TITLE.finditer(text):
                yield p, *m.span(1)
        if "예산" in tags and re.search(r"예산|사업비|편성|투입|투자|지원금", text):
            for m in AMOUNT.finditer(text):
                yield p, *m.span()
        if "참여인원" in tags and re.search(r"참여|모집|참석|대상|참가|선발|수강", text):
            for m in PEOPLE.finditer(text):
                yield p, *m.span()


def read_metadata(src, rules):
    """Only matched source positions become candidates. No examples from the template."""
    lines = src["blocks"]
    by_path = {p["block"]: p for p in lines}
    labeled = list(label_spans(lines))
    semantic = list(extract(src))
    known = {name for rule in rules.values() for name in [rule["label"], *rule["aliases"]]}
    # Korean verb endings such as "헤는" are not field separators.
    boundary = re.compile(
        r"(?:[,，]\s*|\s+)(?=[\w]{1,20}\s*[:：]|(?:"
        + "|".join(re.escape(x) for x in sorted(known, key=len, reverse=True))
        + r")(?:은|는)\s)"
    )
    for key, rule in rules.items():
        labels = [rule["label"], *rule["aliases"]]
        tags = {canonical(x) for x in labels}
        names = set(labels)
        for tag in tags:
            if tag in GROUPS:
                names.update([tag, *GROUPS[tag]])
        # Literal labels are escaped. Do not interpret user-supplied regular expressions.
        marker = re.compile(
            r"(?:^|[\s,;·○□•(])(?:"
            + "|".join(re.escape(x) for x in sorted(names, key=len, reverse=True))
            + r")\s*(?:[：:]|[은는이가](?=\s)|\))\s*",
            re.IGNORECASE,
        )
        hits = []
        for prior in semantic:
            tag = SEMANTIC[prior["key"].split(".")[1]]
            if tag in tags and (rule["kind"] == "date" or tag != "행사일시"):
                hits.append((by_path[prior["block"]], *prior["range"]))
        for p, label, a, b in labeled:
            if canonical(label) in tags:
                hits.append((p, a, b))
        for p in lines:
            text = p["text"]
            for index, m in enumerate(marker.finditer(text)):
                if index >= 120:
                    raise DocumentError("INVALID_VALUE", "한 문단에 동일한 항목이 너무 많습니다.")
                raw = trimmed(text[m.end() :])
                raw = boundary.split(raw, 1)[0]
                hits.append((p, m.end(), m.end() + len(raw.rstrip())))
        if not hits:
            hits.extend(in_prose(lines, tags))
        # Prefer the shortest precise citation starting at each offset.
        used = set()
        for p, a, b in sorted(hits, key=lambda h: h[2] - h[1]):
            text = p["text"]
            value = text[a:b]
            if rule["kind"] == "date":
                match = DAY.match(value)
                if not match or PERIOD.match(value[match.end() :]) or DAY.search(value[match.end() :]):
                    continue
                value = match[0]
                b = a + len(value)
            if rule["kind"] == "number":
                pattern = AMOUNT if "예산" in tags else PEOPLE if "참여인원" in tags else None
                numbers = list(pattern.finditer(value)) if pattern else []
                if len(numbers) == 1:
                    a += numbers[0].start()
                    value = numbers[0][0]
                    b = a + len(value)
            if not fits(rule, value) or (p["block"], a) in used:
                continue
            used.add((p["block"], a))
            row = fact(src, p, key, a, b)
            row["key"] = "custom." + key
            yield row


def recommend(info, purpose):
    """Deterministic suggestions, with related purpose terms first. Nothing is confirmed."""
    blocks = info["blocks"]
    lookup = {p["block"]: p for p in blocks}
    occupied = [(s["block"], *s["range"]) for s in info["bindings"]]
    proposals = []

    def add(p, label, a, b):
        if not p or p["locked"] or len(proposals) >= MAX_SPANS or not 0 <= a < b <= len(p["text"]):
            return
        text = p["text"][a:b]
        if (
            not text.strip()
            or len(text) > 500
            or not SLOT.fullmatch("{" + label + "}")
            or any(c in text for c in "{}\n\t\u3000\u00a0")
            or any(a < i < b for i in p["stops"])
            or any(p["block"] == path and i < b and j > a for path, i, j in occupied)
        ):
            return
        occupied.append((p["block"], a, b))
        proposals.append({"block": p["block"], "range": [a, b], "expect": text, "rule": defaults(label)})

    for row in extract({"id": "draft", "blocks": blocks, "project_id": "", "as_of": ""}):
        label = SEMANTIC[row["key"].split(".")[1]]
        if label == "교육기간" and "교육" not in lookup[row["block"]]["text"]:
            label = "기간"
        add(lookup[row["block"]], label, *row["range"])
    for p, label, a, b in label_spans(blocks):
        add(p, label, a, b)
    for item in proposals.copy():
        old = item["expect"]
        if len(old) < 4:
            continue
        for p in blocks:
            for m in re.finditer(re.escape(old), p["text"]):
                add(p, item["rule"]["label"], *m.span())
    return sorted(proposals, key=lambda s: normalized(s["rule"]["label"]) not in normalized(purpose))
