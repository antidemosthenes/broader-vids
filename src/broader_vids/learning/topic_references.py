import json
import re
from collections import Counter, defaultdict
from heapq import nsmallest

from broader_vids.exploration.domains import normalized
from broader_vids.learning.topic_labels import label_problem


def terms(text):
    for word in normalized(text).split():
        if word.isascii():
            if len(word) > 1 and word not in {
                "the",
                "and",
                "of",
                "for",
                "an",
                "to",
                "in",
                "on",
                "with",
                "is",
                "from",
            }:
                yield word
        else:
            yield word
            for i in range(len(word) - 1):
                yield word[i : i + 2]


def index_topics(structured):
    groups = structured.get("groups", {})
    labels = set(groups.get("topic_interest", {})) | set(
        structured.get("depth_models", {})
    )
    examples = defaultdict(list)
    index = defaultdict(set)
    for original, label, summary in structured.get("corrections", {}).values():
        if label_problem(original) or label_problem(label):
            continue
        labels.add(label)
        if len(examples[label]) < 3:
            summary = re.sub(
                r"https?://\S+|(?:youtube|bilibili):\S+|BV\w{10}",
                "",
                summary,
                flags=re.I,
            )[:180]
            example = (original, label, summary)
            if example not in examples[label]:
                examples[label].append(example)
        for token in terms(original):
            index[token].add(label)
    for label in labels:
        if not label_problem(label):
            for token in terms(label):
                index[token].add(label)
    return index, examples


def references(compiled, pending):
    index, examples = compiled
    if not index:
        return {}
    ranked = []
    for number, item in enumerate(pending.values()):
        topics = item["topics"]["specific"]
        if not topics:
            continue
        weights = Counter()
        for weight, text in (
            (6, " ".join(topics)),
            (3, item["title"]),
            (1, item["summary"]),
        ):
            for token in set(terms(text)):
                weights[token] += weight
        scores = defaultdict(int)
        for token, weight in weights.items():
            for label in index.get(token, ()):
                scores[label] += weight
        for topic in topics:
            key = normalized(topic)
            if key in scores:
                scores[key] += 12
        for label in nsmallest(5, scores, key=lambda k: (-scores[k], k)):
            ranked.append((-scores[label], number, label))
    labels = []
    samples = []
    choices = {}
    sample_ids = {}
    refs = {
        "labels": labels,
        "examples": samples,
        "choices": choices,
        "sample_ids": sample_ids,
    }

    def fits():
        return len(json.dumps(refs, ensure_ascii=False, separators=(",", ":"))) <= 5960

    for _, number, label in sorted(ranked):
        fresh = label not in labels
        if fresh:
            if len(labels) >= 60:
                continue
            labels.append(label)
        key = str(number)
        row = choices.setdefault(key, [])
        row.append(labels.index(label))
        if not fits():
            row.pop()
            if not row:
                del choices[key]
            if fresh:
                labels.pop()
    for key, row in choices.items():
        selected = []
        for i in row:
            if len(selected) == 3:
                break
            for example in examples.get(labels[i], ()):
                if len(selected) == 3:
                    break
                fresh = example not in samples
                if fresh:
                    if len(samples) == 12:
                        continue
                    samples.append(example)
                idx = samples.index(example)
                if idx in selected:
                    continue
                sample_ids[key] = selected
                selected.append(idx)
                if not fits():
                    selected.pop()
                    if not selected:
                        del sample_ids[key]
                    if fresh:
                        samples.pop()
    return refs if choices else {}


def mappings(response, refs, pending):
    rows = response.get("topic_mappings")
    if not refs or not isinstance(rows, list) or len(rows) > 35:
        return {}
    positions = {key: str(i) for i, key in enumerate(pending)}
    result = {}
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("canonical_id")
        if not isinstance(key, str) or key not in positions:
            continue
        if key in seen:
            result.pop(key, None)
            continue
        seen.add(key)
        rationale = row.get("rationale")
        allowed = refs["choices"].get(positions[key], [])
        if (
            set(row) == {"canonical_id", "topic", "confidence", "rationale"}
            and row["confidence"] in ("medium", "high")
            and isinstance(rationale, str)
            and 1 <= len(rationale.strip()) <= 300
            and any(row["topic"] == refs["labels"][i] for i in allowed)
        ):
            result[key] = row["topic"]
    return result
