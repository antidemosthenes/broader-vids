from contextlib import contextmanager, suppress
import hashlib
import json
from pathlib import Path

from broader_vids.recommendations.originality import context_identity

INPUT_VERSION = 2


def caption_blocks(cues):
    blocks, refs = [], {}
    group = []
    size = 0

    def flush():
        first = group[0]
        key = first["id"] if len(group) == 1 else f"B{len(blocks) + 1}"
        refs[key] = [c["id"] for c in group]
        blocks.append(
            dict(
                id=key,
                start=first["start"],
                end=max(c["end"] for c in group),
                text=" ".join(c["text"] for c in group),
            )
        )

    for cue in cues:
        if group and (
            int(cue["id"][1:]) != int(group[-1]["id"][1:]) + 1
            or cue["start"] - group[-1]["end"] > 2
            or cue["end"] - group[0]["start"] > 20
            or group[0]["end"] - group[0]["start"] > 20
            or cue["start"] < group[-1]["start"]
            or size + len(cue["text"]) + 1 > 400
        ):
            flush()
            group = []
            size = 0
        size += len(cue["text"]) + bool(group)
        group.append(cue)
    if group:
        flush()
    return blocks, refs


def resolve_refs(card, refs):
    fields = [card[key] for key in ("topics", "audience") if key in card]
    for criterion in card["criteria"].values():
        fields.extend(criterion["observations"])
    for field in fields:
        field["evidence_ids"] = [
            source
            for key in dict.fromkeys(field["evidence_ids"])
            for source in refs.get(key, (key,))
        ]


def evidence_identity(run, frames):
    state = run["state"]
    return {
        "media_sha256": state["media"]["sha256"],
        "caption_sha256": state["caption_excerpt"]["sha256"],
        "frame_sha256": [frame["sha256"] for frame in frames],
        **context_identity(run["settings"].get("originality_context")),
    }


def evidence_ids(run, cues, frames):
    signals = (run["settings"].get("originality_context") or {}).get("signals", [])
    return {item["id"] for group in (cues, frames, signals) for item in group}


def _preserves_detail(image, small):
    from PIL import Image, ImageChops

    with (
        small.resize(image.size, Image.Resampling.BICUBIC) as restored,
        ImageChops.difference(image, restored) as loss,
    ):
        # Check each channel so thin lines of equal brightness stay visible.
        if any(peak > 48 for _, peak in loss.getextrema()):
            return False
        grid = tuple(max(1, n // 24) for n in image.size)
        with loss.resize(grid, Image.Resampling.BOX) as tiles:
            return all(peak <= 6 for _, peak in tiles.getextrema())


def _frame(frame, target):
    from PIL import Image

    path = Path(frame["path"])
    with Image.open(path) as image:
        size = image.size
        if target and image.mode == "RGB" and not frame.get("reason"):
            for edge in (512, 640):
                if edge >= max(size):
                    break
                dims = tuple(max(1, round(n * edge / max(size))) for n in size)
                with image.resize(dims, Image.Resampling.LANCZOS) as small:
                    if _preserves_detail(image, small):
                        with target.open("xb+") as handle:
                            small.save(handle, "PNG", compress_level=1)
                            handle.seek(0)
                            digest = hashlib.file_digest(handle, "sha256").hexdigest()
                        return target, dims, digest
    return path, size, frame["sha256"]


@contextmanager
def prepare_images(frames, root, adaptive):
    paths, submitted = [], []
    # The evidence lease gives each frame one exclusive scratch path across retries.
    targets = []
    try:
        for i, frame in enumerate(frames):
            target = root / f".submission-{i}.png" if adaptive else None
            try:
                if target:
                    targets.append(target)
                    target.unlink(missing_ok=True)
                path, dims, digest = _frame(frame, target)
            except (ImportError, OSError, ValueError):
                path, dims, digest = Path(frame["path"]), None, frame["sha256"]
            paths.append(path)
            submitted.append(dict(id=frame["id"], dimensions=dims, sha256=digest))
        yield paths, submitted
    finally:
        for target in targets:
            # Compaction retries locked files without discarding a valid model response.
            with suppress(OSError):
                target.unlink(missing_ok=True)


def caption_rows(cues):
    return [[c["id"], c["start"], c["end"], c["text"]] for c in cues]


def caption_size(cues):
    return len(
        json.dumps(caption_rows(cues), ensure_ascii=False, separators=(",", ":"))
    )
