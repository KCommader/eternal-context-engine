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
