"""The model's tokenizer in about a tenth of the memory.

The `tokenizers` library keeps this 250,000-piece vocabulary in structures that take
about 280 MB. Here the library still does the text clean-up and word splitting, with an
empty vocabulary, and the pieces live in one plain dictionary. The ids are the same.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import numpy as np


def supported(spec: dict) -> bool:
    model, post = spec["model"], spec.get("post_processor") or {}
    single = [next(iter(step)) for step in post.get("single", [])]
    return (
        model.get("type") == "Unigram"
        and model.get("unk_id") is not None
        and not model.get("byte_fallback")
        and post.get("type") == "TemplateProcessing"
        and single == ["SpecialToken", "Sequence", "SpecialToken"]
        and not any(t["single_word"] or t["rstrip"] for t in spec.get("added_tokens", []))
    )


def write_vocabulary(tokenizer_json: Path, target: Path) -> None:
    """Split tokenizer.json into its (small) rules and its (large) vocabulary."""
    spec = json.loads(tokenizer_json.read_text(encoding="utf-8"))
    if not supported(spec):
        raise ValueError("this kind of tokenizer is not supported")
    vocab = spec["model"]["vocab"]
    spec["model"]["vocab"] = [vocab[spec["model"]["unk_id"]]]
    unk_id, spec["model"]["unk_id"] = spec["model"]["unk_id"], 0
    pieces = [piece for piece, _ in vocab]
    if any("\n" in piece for piece in pieces):
        raise ValueError("a piece contains a line break")
    with target.open("wb") as f:
        np.savez(
            f, rules=np.array(json.dumps(spec)), unk_id=unk_id,
            pieces=np.frombuffer("\n".join(pieces).encode("utf-8"), dtype=np.uint8),
            scores=np.array([score for _, score in vocab], dtype=np.float64),
        )


class LightTokenizer:
    def __init__(self, vocabulary: Path, max_length: int):
        from tokenizers import Tokenizer

        with np.load(vocabulary) as data:
            rules = json.loads(str(data["rules"]))
            self._unk = int(data["unk_id"])
            self._scores = data["scores"].tolist()
            pieces = data["pieces"].tobytes().decode("utf-8").split("\n")
        self._ids = {piece: i for i, piece in enumerate(pieces)}
        self._longest = max(map(len, pieces))
        self._unk_score = min(self._scores) - 10.0
        added = {t["content"]: t for t in rules.get("added_tokens", [])}
        self._added = {content: t["id"] for content, t in added.items()}
        self._split = re.compile("(" + "|".join(
            (r"\s*" if t["lstrip"] else "") + re.escape(content) for content, t in added.items()
        ) + ")") if added else None
        special = rules["post_processor"]["special_tokens"]
        first, _, last = rules["post_processor"]["single"]
        self._first = special[first["SpecialToken"]["id"]]["ids"]
        self._last = special[last["SpecialToken"]["id"]]["ids"]
        self._room = max_length - len(self._first) - len(self._last)
        small = Tokenizer.from_str(json.dumps(rules))
        self._normalize, self._words = small.normalizer.normalize_str, small.pre_tokenizer.pre_tokenize_str
        self._pieces_of = lru_cache(maxsize=20_000)(self._best_split)

    def _best_split(self, word: str) -> tuple[int, ...]:
        """The most probable way to cut a word into known pieces (Viterbi)."""
        size, ids, scores = len(word), self._ids, self._scores
        best: list[tuple[float, int, int] | None] = [None] * (size + 1)  # score, start, id
        best[0] = (0.0, 0, 0)
        for start in range(size):
            so_far = best[start][0]
            for end in range(start + 1, min(size, start + self._longest) + 1):
                piece = ids.get(word[start:end])
                if piece is not None:
                    score = so_far + scores[piece]
                    if best[end] is None or score > best[end][0]:
                        best[end] = (score, start, piece)
                elif end == start + 1:
                    score = so_far + self._unk_score
                    if best[end] is None or score > best[end][0]:
                        best[end] = (score, start, self._unk)
        out: list[int] = []
        end = size
        while end:
            _, start, piece = best[end]
            if not (piece == self._unk and out and out[-1] == self._unk):  # unknown runs count once
                out.append(piece)
            end = start
        return tuple(reversed(out))

    def encode(self, text: str) -> list[int]:
        ids: list[int] = []
        for i, part in enumerate(self._split.split(text) if self._split else [text]):
            if i % 2:
                ids.append(self._added[part.strip()])
            elif part:
                for word, _ in self._words(self._normalize(part)):
                    ids.extend(self._pieces_of(word))
            if len(ids) >= self._room:
                break
        return self._first + ids[:self._room] + self._last
