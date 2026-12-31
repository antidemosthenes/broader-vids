import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from html import unescape

from broader_vids.discovery.languages import simplified


COLLECTION_SERIES_POLICY = 12
_INCOMPLETE = "Collection metadata is incomplete or inconsistent."
_NO_SEQUENCE = "No clear shared title or episode sequence for this course."
_AMBIGUOUS = "Conflicting episode numbers or course identities."
_BV = re.compile(r"BV[0-9A-Za-z]{10}")
_MARKER = re.compile(
    r"第\s*([0-9零〇一二两三四五六七八九十百千]{1,8})\s*(?:讲|课时|课|集|节)"
    r"|(?<![a-z0-9])(?:lecture|lesson|part|ep(?:isode)?|course)\s*[.#:-]?\s*([0-9]{1,5})(?![a-z0-9])"
    r"|(?<!^)#\s*(?P<hash_number>[0-9]{1,5})(?![a-z0-9]|\.[0-9])"
)
_LABEL_BRACKETS = re.compile(r"【([^【】]+)】|〖([^〖〗]+)〗|\[([^\[\]]+)\]")
_LEADING = re.compile(
    r"^(?:[\[(【#]\s*)?([0-9]{1,3}|[零〇一二两三四五六七八九十百]{1,5})"
    r"(?:\s*[】\])、:_-]\s*|\.(?!\d)\s*|\s+)(?=\S)"
)
_SEPARATOR = re.compile(r"[-‐‑–—_|:·【】〖〗\[\]《》]+")
_PROMO = re.compile(
    r"[\[【〖(]\s*(?:高清|超清|附课件|含课件|课件教案|附讲义|1080p|4k)\s*[\]】〗)]"
)
_GENERIC = {
    "正片",
    "合集",
    "全集",
    "课程",
    "视频",
    "公开课",
    "优质课",
    "lectures",
    "course",
    "main",
}
_SOURCE = re.compile(
    r"[\u4e00-\u9fff]{1,20}(?:老师|教授|大学|学院|讲师)"
    r"|\b(?:[a-z]+ +){1,3}(?:university|college|institute)\b"
    r"|\b(?:university|college|institute) of [a-z]+\b"
    r"|(?:主讲|讲师|授课教师|professor|instructor|prof\.)\s*:?\s*[\w. ]{1,60}"
    r"|(?:19|20)\d{2}|第[一二三四五六七八九十\d]+版"
)
_EXTRA = re.compile(
    r"预告片?|宣传片|课程介绍|开课通知|\b(?:trailer|announcement|promo)\b"
)


def _positive(value):
    return type(value) is int and value > 0


def _title(value):
    return value.strip() if isinstance(value, str) else ""


def _episode(row, season_id, section_id):
    if not isinstance(row, dict):
        return None
    arc = row.get("arc")
    if not isinstance(arc, dict):
        return None
    bv = row.get("bvid") or arc.get("bvid")
    duration = arc.get("duration")
    title = _title(arc.get("title"))
    if (
        not isinstance(bv, str)
        or not _BV.fullmatch(bv)
        or arc.get("bvid", bv) != bv
        or row.get("season_id", season_id) != season_id
        or row.get("section_id", section_id) != section_id
        or (row.get("aid") and arc.get("aid", row["aid"]) != row["aid"])
        or not _positive(duration)
        or not title
    ):
        return None
    owner = arc.get("owner") or arc.get("author")
    mid = owner.get("mid") if isinstance(owner, dict) else None
    return {
        "video_id": bv,
        "title": title,
        "display_title": _title(row.get("title")),
        "duration": duration,
        "creator_id": mid if _positive(mid) else None,
        "section_id": section_id,
    }


def collection_snapshot(view, archive_duration):
    """Match the verified collection once and retain only the selected series evidence."""
    season = view.get("ugc_season")
    if season is None and not view.get("season_id"):
        return None
    invalid = {"reason": _INCOMPLETE}
    if not isinstance(season, dict):
        return invalid
    season_id, count = season.get("id"), season.get("ep_count")
    sections = season.get("sections")
    if (
        not _positive(season_id)
        or not _positive(count)
        or view.get("season_id", season_id) != season_id
        or not isinstance(sections, list)
    ):
        return invalid
    video_id = view.get("bvid")
    if not isinstance(video_id, str) or not _positive(archive_duration):
        return invalid
    all_episodes, section_ids = {}, set()
    selected_section = ""
    total = 0
    for section in sections:
        if not isinstance(section, dict):
            return invalid
        section_id = section.get("id", section.get("section_id"))
        rows = section.get("episodes")
        if (
            not _positive(section_id)
            or section_id in section_ids
            or section.get("season_id", season_id) != season_id
            or not isinstance(rows, list)
        ):
            return invalid
        section_ids.add(section_id)
        total += len(rows)
        for row in rows:
            episode = _episode(row, season_id, section_id)
            if not episode:
                return invalid
            bv = episode["video_id"]
            if bv in all_episodes and all_episodes[bv] != episode:
                return invalid
            if bv == video_id:
                if (
                    (
                        view.get("aid")
                        and row.get("aid", row["arc"].get("aid", view["aid"]))
                        != view["aid"]
                    )
                    or archive_duration != episode["duration"]
                    or view.get("duration", archive_duration) != archive_duration
                    or (
                        _title(view.get("title"))
                        and _identity_text(view["title"])
                        != _identity_text(episode["title"])
                    )
                ):
                    return invalid
                selected_section = _title(section.get("title"))
            all_episodes[bv] = episode
    if total != count or video_id not in all_episodes:
        return invalid
    selected = all_episodes[video_id]
    collection_title = _title(season.get("title"))
    return {
        "video_id": video_id,
        "collection_id": season_id,
        "collection_title": collection_title,
        "collection_size": len(all_episodes),
        "section_id": selected["section_id"],
        "section_title": selected_section,
        **_collection_group(
            selected, all_episodes.values(), collection_title, selected_section
        ),
    }


def collection_details(snapshot, video_id):
    """Reject incomplete cached matches before they reach classification or ranking."""
    invalid = {"reason": _INCOMPLETE}
    if snapshot.get("video_id") != video_id:
        return invalid
    size = snapshot.get("collection_size")
    if (
        not _positive(size)
        or not _positive(snapshot.get("collection_id"))
        or not _positive(snapshot.get("section_id"))
    ):
        return invalid
    fields = (
        "collection_id",
        "collection_title",
        "collection_size",
        "section_id",
        "section_title",
    )
    details = {key: snapshot[key] for key in fields if key in snapshot}
    if "reason" in snapshot:
        return {**details, "reason": snapshot["reason"]}
    ids = snapshot.get("member_ids")
    titles = snapshot.get("part_titles")
    if (
        not isinstance(ids, list)
        or not 2 <= len(ids) <= size
        or not _positive(snapshot.get("part_count"))
        or snapshot.get("part_count") != len(ids)
        or video_id not in ids
        or not all(isinstance(bv, str) and _BV.fullmatch(bv) for bv in ids)
        or len(set(ids)) != len(ids)
        or not _positive(snapshot.get("total_duration_seconds"))
        or not _title(snapshot.get("series_name"))
        or not _title(snapshot.get("matching_rule"))
        or not isinstance(titles, list)
        or len(titles) != min(12, len(ids))
        or not all(_title(title) and len(title) <= 120 for title in titles)
    ):
        return invalid
    for key in (
        "series_name",
        "matching_rule",
        "part_count",
        "total_duration_seconds",
        "member_ids",
        "part_titles",
    ):
        details[key] = snapshot[key]
    return details


def _number(text):
    if text.isdecimal():
        return int(text)
    text = text.replace("〇", "零").replace("两", "二")
    digits = "零一二三四五六七八九"
    units = {"十": 10, "百": 100, "千": 1000}
    if all(c in digits for c in text):
        return int("".join(str(digits.index(c)) for c in text))
    total, current, previous = 0, 0, 10000
    for c in text:
        if c in digits:
            if current:
                return 0
            current = digits.index(c)
        elif c in units and units[c] < previous:
            previous = units[c]
            total += (current or 1) * previous
            current = 0
        else:
            return 0
    return total + current


@lru_cache(maxsize=2048)
def _normalize(value):
    text = simplified(unicodedata.normalize("NFKC", unescape(value)).casefold())
    return _PROMO.sub(" ", text).strip()


def _identity_text(value):
    """Ignore paired label brackets while preserving their contents and episode numbers."""
    return _LABEL_BRACKETS.sub(lambda match: match[match.lastindex], _normalize(value))


def _name(value):
    name = re.sub(r"[\W_]+", " ", value).strip()
    name = re.sub(r"(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff])", "", name)
    return "" if name in _GENERIC or not any(c.isalpha() for c in name) else name


@dataclass(frozen=True, slots=True)
class _Title:
    text: str
    number: int | None
    stem: str
    leading: str
    sources: frozenset[str]
    hash_label: str


@lru_cache(maxsize=4096)
def _analyze(title, display):
    original = title
    title = _normalize(title)
    display = _normalize(display) or title
    numbers, stems, sources = set(), set(), set()
    leading = ""
    hash_label = ""
    body = title
    for text in dict.fromkeys((title, display)):
        markers = list(_MARKER.finditer(text))
        prefix = _LEADING.match(text)
        if len(markers) > 1 or _EXTRA.search(text):
            return None
        if prefix:
            numbers.add(_number(prefix[1]))
            rest = text[prefix.end() :]
            if text == title or _name(rest) == _name(title):
                leading = "decimal" if prefix[1].isdecimal() else "chinese"
                body = rest
        if markers:
            marker = markers[0]
            numbers.add(_number(marker[marker.lastindex]))
            label = text[prefix.end() if prefix else 0 : marker.start()]
            if marker["hash_number"]:
                label = _identity_text(label)
                if text == title:
                    raw = unicodedata.normalize("NFKC", unescape(original))
                    if leading_prefix := _LEADING.match(raw):
                        raw = raw[leading_prefix.end() :]
                    hash_label = re.split(r"#\s*(?=[0-9])", raw, maxsplit=1)[0].strip()
            stem = _name(label)
            if stem:
                stems.add(stem)
            if text == title:
                body = body.replace(marker[0], " ")
        sources.update(_SOURCE.findall(text))
    if len(numbers) > 1 or len(stems) > 1:
        return None
    number = next(iter(numbers), None)
    stem = next(iter(stems), "")
    if number == 0 or (number and 1900 <= number <= 2099):
        return None
    if number and not leading and not _MARKER.search(title):
        if not stem or stem not in _name(_identity_text(title)):
            return None
    return _Title(
        " ".join(body.split()), number, stem, leading, frozenset(sources), hash_label
    )


@lru_cache(maxsize=4096)
def _layout(original):
    """Keep the episode marker in its original field and replace only its number."""
    text = re.sub(r"[‐‑–—]+", "-", _normalize(original))
    marker = _MARKER.search(text)
    prefix = _LEADING.match(text)
    if marker:
        number = marker[marker.lastindex]
        field = marker[0].replace(number, "{n}").replace(" ", "")
        text = text[: marker.start()] + field + text[marker.end() :]
    elif prefix:
        field = "{n}"
        text = text[: prefix.start(1)] + field + text[prefix.end(1) :]
    else:
        field = ""

    fields, separators = [], [""]
    for part in re.split(f"({_SEPARATOR.pattern})", text):
        part = part.strip()
        if not part:
            continue
        if _SEPARATOR.fullmatch(part):
            separators[-1] += part
        else:
            fields.append(part)
            separators.append("")
    if (field and field not in fields) or len(fields) < (3 if field else 2):
        return None
    return (tuple(separators), fields.index(field) if field else -1, field), tuple(
        fields
    )


def _series_field(value, left, right, numbered):
    name = _name(value)
    letters = sum(c.isalpha() for c in name)
    width = letters + bool(left) + bool(right)
    return (
        letters >= 2
        and width >= (3 if numbered else 4)
        and not _SOURCE.fullmatch(value)
    )


def _pattern_group(selected, peers):
    """Infer stable field positions from titles with the same episode and topic layout."""
    layout = _layout(selected["title"])
    if not layout:
        return None
    shape, fields = layout
    separators, marker_index, marker = shape
    if not marker and len(fields) == 2 and not (separators[0] or separators[-1]):
        return None
    aligned = []
    for row, title in peers:
        other = _layout(row["title"])
        if other and other[0] == shape:
            aligned.append((row, title, other[1]))
    if len(aligned) < 2:
        return None

    candidates, eligible = {}, set()
    conflict = False
    for i, value in enumerate(fields):
        if i == marker_index or not _series_field(
            value, separators[i], separators[i + 1], marker
        ):
            continue
        eligible.add(i)
        column = [parts[i] for _, _, parts in aligned]
        members = tuple(j for j, part in enumerate(column) if part == value)
        if len(members) < 2:
            continue
        if marker:
            numbers = {aligned[j][1].number for j in members}
            if len(numbers) != len(members) or not _consecutive(numbers):
                conflict = True
                continue
        alternatives = Counter(part for part in column if part != value)
        separates_series = any(count >= 2 for count in alternatives.values())
        priority = (separates_series, len(members))
        candidates[members] = max(priority, candidates.get(members, priority))
    if not candidates:
        return {"reason": _AMBIGUOUS} if conflict else None
    best = max(candidates, key=candidates.get)
    if list(candidates.values()).count(candidates[best]) > 1:
        return {"reason": _AMBIGUOUS}
    group = [aligned[j] for j in best]
    fixed = [
        i
        for i, value in enumerate(fields)
        if i != marker_index and all(parts[i] == value for _, _, parts in group)
    ]
    if not marker and len(fixed) == len(fields):
        return None
    if len({t.sources for _, t, _ in group if t.sources}) > 1:
        return {"reason": _AMBIGUOUS}
    name = "-".join(fields[i] for i in fixed if i in eligible)
    pattern = (
        "".join(
            separators[i] + (value if i in fixed or i == marker_index else "{topic}")
            for i, value in enumerate(fields)
        )
        + separators[-1]
    )
    rule = f"Title pattern {pattern}"
    if marker:
        return _numbered_group(name, [(row, t) for row, t, _ in group], rule)
    return _group_details(name, rule, [row for row, _, _ in group])


def _tokens(text):
    return re.findall(r"[a-z0-9]+|.", text)


def _edges(parts, start, size):
    end = start + size
    return parts[start - 1] if start else "", parts[end] if end < len(parts) else ""


def _labels(left, right):
    """Find distinctive consecutive text at any position in both original titles."""
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    for i, j, size in matcher.get_matching_blocks():
        if not size:
            continue
        tokens = left[i : i + size]
        while tokens and not tokens[0].isalnum():
            i, j = i + 1, j + 1
            tokens = tokens[1:]
        while tokens and not tokens[-1].isalnum():
            tokens.pop()
        if not tokens:
            continue
        edges = [_edges(left, i, len(tokens)), _edges(right, j, len(tokens))]
        if any("/" in edge for edge in edges):
            continue
        label = "".join(tokens)
        if not _name(label) or _SOURCE.fullmatch(label):
            continue
        han = len(re.findall(r"[\u4e00-\u9fff]", label))
        words = sum(word not in _GENERIC for word in re.findall(r"[a-z]+", label))
        marked = all(
            a in ("【", "〖", "[", "《", "(") and b in ("】", "〗", "]", "》", ")")
            for a, b in edges
        )
        if (
            han >= 6
            or words >= 3
            or (han >= 4 and label.endswith(("系列", "课程", "课堂")))
        ):
            yield label, False
        elif marked and (han >= 4 or words >= 2):
            yield label, True


def _positions(pattern, original):
    text = " ".join(_normalize(original).split())
    for match in pattern.finditer(text):
        before = text[: match.start()]
        after = text[match.end() :]
        if not any(c.isalnum() for c in before):
            yield "start"
        elif not any(c.isalnum() for c in after):
            # Keep a sole source initialism attached to a shared English subject.
            if (
                match[0].isascii()
                and re.fullmatch(r"[a-z]{2,8}\s+", before)
                and original.split(maxsplit=1)[0].isupper()
            ):
                yield ("end", before.strip())
            else:
                yield "end"
        else:
            yield sum(bool(part.strip()) for part in _SEPARATOR.split(before))


def _shared_group(target, peers, selected):
    left = _tokens(target.text)
    labels = set()
    for row, other in peers:
        if row["video_id"] != selected["video_id"]:
            labels.update(_labels(left, _tokens(other.text)))
    candidates = {}
    for label, marked in labels:
        if marked:
            pattern = re.compile(r"[【〖\[《(]" + re.escape(label) + r"[】〗\]》)]")
        else:
            start = r"(?<![a-z0-9/])" if label[0].isascii() else r"(?<!/)"
            end = r"(?![a-z0-9/])" if label[-1].isascii() else r"(?!/)"
            pattern = re.compile(start + re.escape(label) + end)
        for position in _positions(pattern, selected["title"]):
            members = tuple(
                i
                for i, (row, _) in enumerate(peers)
                if position in _positions(pattern, row["title"])
            )
            if len(members) >= 2:
                candidates[members] = max(
                    label, candidates.get(members, ""), key=lambda x: (len(x), x)
                )
    if not candidates:
        return "", []
    best = max(candidates, key=len)
    if sum(len(group) == len(best) for group in candidates) > 1:
        return None, []
    return candidates[best], [peers[i] for i in best]


def _collection_group(selected, episodes, collection_title, section_title):
    """Compare the selected title directly with every verified title in the collection."""
    target = _analyze(selected["title"], selected["display_title"])
    if not target:
        return {"reason": _NO_SEQUENCE}
    peers = []
    for row in episodes:
        title = _analyze(row["title"], row["display_title"])
        if not title or row["creator_id"] != selected["creator_id"]:
            continue
        if bool(title.hash_label) != bool(target.hash_label):
            continue
        if title.sources != target.sources and (
            title.sources and target.sources or target.number
        ):
            continue
        peers.append((row, title))

    if len(peers) < 2:
        return {"reason": _NO_SEQUENCE}
    if target.hash_label:
        if not target.stem:
            return {"reason": _NO_SEQUENCE}
        named = [(row, t) for row, t in peers if t.stem == target.stem]
        return _numbered_group(
            target.hash_label, named, f"Title pattern {target.hash_label}#{{n}}"
        )
    pattern = _pattern_group(selected, peers)
    if pattern:
        return pattern
    numbered = all(t.number for _, t in peers)
    name, group = ("", []) if numbered else _shared_group(target, peers, selected)
    if target.stem and all(t.number for _, t in group):
        named = [(row, t) for row, t in peers if t.stem == target.stem]
        if len(named) >= 2:
            return _numbered_group(
                target.stem, named, "Matching course name and episode sequence"
            )
    if numbered:
        name, group = _shared_group(target, peers, selected)
    if name is None:
        return {"reason": _AMBIGUOUS}
    if group:
        if len({t.sources for _, t in group if t.sources}) > 1:
            return {"reason": _AMBIGUOUS}
        if all(t.number for _, t in group):
            return _numbered_group(
                name, group, "Shared title text and episode sequence"
            )
        return _group_details(
            name, "Shared text in the same title position", [row for row, _ in group]
        )

    section = _name(_normalize(section_title))
    if not target.number or target.stem or _layout(selected["title"]):
        return {"reason": _NO_SEQUENCE}
    if not target.leading and not (
        section and (selected["creator_id"] or target.sources)
    ):
        return {"reason": _NO_SEQUENCE}
    local = [
        (row, t)
        for row, t in peers
        if row["section_id"] == selected["section_id"]
        and t.number
        and not t.stem
        and t.leading == target.leading
        and not _layout(row["title"])
    ]
    name = section or collection_title or "Numbered lessons"
    rule = (
        "Consecutive leading numbers"
        if target.leading
        else "Section name and episode sequence"
    )
    return _numbered_group(name, local, rule, anchor=target.number)


def _consecutive(numbers):
    return any(number + 1 in numbers for number in numbers)


def _numbered_group(name, group, rule, anchor=None):
    members = {t.number: row for row, t in group}
    if len(members) != len(group):
        return {"reason": _AMBIGUOUS}
    if anchor is not None:
        first = last = anchor
        while first - 1 in members:
            first -= 1
        while last + 1 in members:
            last += 1
        members = {n: members[n] for n in range(first, last + 1)}
    if not _consecutive(members):
        return {"reason": _NO_SEQUENCE}
    return _group_details(name, rule, [members[n] for n in sorted(members)])


def _group_details(name, rule, ordered):
    duration = sum(row["duration"] for row in ordered)
    return {
        "series_name": name,
        "matching_rule": rule,
        "part_count": len(ordered),
        "total_duration_seconds": duration,
        "member_ids": [row["video_id"] for row in ordered],
        "part_titles": [
            row["title"][:120]
            for row in (ordered[:6] + ordered[-6:] if len(ordered) > 12 else ordered)
        ],
    }
