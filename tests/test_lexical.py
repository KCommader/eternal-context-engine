"""Lexical (BM25) tokenizer and index: short names, accents, filters."""

import engine


def test_short_names_are_tokens():
    assert "xyz" in engine._lexical_tokens("XYZ status")
    assert "xsp" in engine._lexical_tokens("XSP reject alert")


def test_accents_fold_and_spanish_stopwords_drop():
    tokens = engine._lexical_tokens("Estructura de la fence: energía para todos")
    assert "energia" in tokens
    assert "fence" in tokens
    assert "para" not in tokens and "todos" not in tokens


def _index():
    return engine._LexicalIndex(
        ids=["a", "b", "c"],
        paths=["Projects/xyz/STATUS.md", "Migration/chat.md", "Projects/orchard/MASTER.md"],
        namespaces=["projects", "migration", "projects"],
        texts=[
            "XYZ app status: gear tab shipped",
            "old chat that mentions XYZ once among many other words here",
            "orchard fence structure",
        ],
    )


def test_bm25_ranks_and_skips_nonmatching_chunks():
    index = _index()
    assert index.top_ids(engine._lexical_tokens("XYZ status"), 5) == ["a", "b"]
    assert index.top_ids(engine._lexical_tokens("nothing matches"), 5) == []


def test_bm25_filters_apply_before_ranking():
    index = _index()
    mask = index.allowed_mask(None, {"migration"}, None)
    assert index.top_ids(["xyz"], 5, mask) == ["a"]
    mask = index.allowed_mask(None, None, "projects/orchard")
    assert index.top_ids(engine._lexical_tokens("fence"), 5, mask) == ["c"]
    mask = index.allowed_mask({"migration"}, None, None)
    assert index.top_ids(["xyz"], 5, mask) == ["b"]


def test_prefilter_sql_quotes_values():
    sql = engine.OmniscienceEngine._prefilter_sql(None, {"projects"}, {"o'brien"}, "Projects/X")
    assert "IN ('projects')" in sql
    assert "'o''brien'" in sql
    assert "LIKE 'projects/x%'" in sql


def test_source_weight_prefers_curated_notes():
    assert engine._source_weight("Core/USER.md") == 1.0
    assert engine._source_weight("Agents/helper/signals/x.md") < engine._source_weight("Agents/claude/PLAYBOOK.md")
    assert engine._source_weight("Agents/claude/signals/x.md") == engine.SIGNAL_LOG_WEIGHT
    assert engine._source_weight("Migration/ChatGPT/x.md") < engine._source_weight("Agents/grok/x.md")
    assert engine._source_weight("Archive/MEMORY.md") == 1.0
    assert engine._source_weight("Archive/short_expired/old.md") < 1.0


def test_diverse_top_drops_copies_and_caps_chunks_per_file():
    rows = [
        {"path": "a.md", "text": "one"},
        {"path": "a.md", "text": "two"},
        {"path": "a.md", "text": "three"},
        {"path": "copy/b.md", "text": "same note"},
        {"path": "other/b.md", "text": "same note"},
        {"path": "c.md", "text": "four"},
    ]
    picked = engine._diverse_top(rows, 5)
    assert [r["path"] for r in picked] == ["a.md", "a.md", "copy/b.md", "c.md"]


def test_section_mask_routes_to_named_folders():
    index = _index()
    mask = index.section_mask(engine._lexical_tokens("Orchard fence"))
    assert index.top_ids(engine._lexical_tokens("Orchard fence"), 5, mask) == ["c"]
    assert index.section_mask(engine._lexical_tokens("nada")) is None or not index.section_mask(["nada"]).any()


def test_small_index_scores_use_reference_rarity():
    main = _index()
    delta = engine._LexicalIndex(["d"], ["Projects/new.md"], ["projects"], ["orchard update"])
    alone = delta.top_scored(["orchard"], 5)[0][1]
    with_ref = delta.top_scored(["orchard"], 5, ref=main)[0][1]
    assert with_ref > alone  # one match among four chunks is rarer than one among one
