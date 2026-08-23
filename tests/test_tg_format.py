import json

from papyrus_rex.models import Summary
from papyrus_rex.tg.format import (
    TELEGRAM_MESSAGE_LIMIT,
    escape_html,
    format_digest_header,
    format_digest_tail,
    format_post,
    split_message,
)


def _item(**overrides):
    defaults = dict(
        title="Title with <angle> & ampersand",
        url="https://arxiv.org/abs/2607.01904",
        source="arxiv",
        published_at="2026-07-04T12:00:00+00:00",
        extra_json="{}",
    )
    defaults.update(overrides)
    return defaults


def test_escape_html_escapes_angle_brackets_and_ampersand():
    assert escape_html("<b>A & B</b>") == "&lt;b&gt;A &amp; B&lt;/b&gt;"


def test_escape_html_does_not_double_escape_ampersand_in_entities():
    # порядок замен важен: сначала & потом < >
    assert escape_html("a < b & c > d") == "a &lt; b &amp; c &gt; d"


def test_format_post_includes_score_source_date_and_escapes_title():
    summary = Summary(
        overview="An overview <paragraph> & some details.",
        tldr=["bullet one", "bullet two"],
        how_to_apply="Run a measurable experiment.",
    )
    text = format_post(_item(), score=8, summary=summary)

    assert "⭐ 8/10 · arXiv · 2026-07-04" in text
    assert "&lt;angle&gt;" in text
    assert "&amp;" in text
    assert "An overview &lt;paragraph&gt; &amp; some details." in text
    assert "• bullet one" in text
    assert "• bullet two" in text
    assert "<i>Как мы можем применить это у себя:</i> Run a measurable experiment." in text
    assert '<a href="https://arxiv.org/abs/2607.01904">arXiv</a>' in text
    # overview идёт перед буллетами
    assert text.index("An overview") < text.index("bullet one")


def test_format_post_includes_canonical_article_tags():
    summary = Summary(overview="o", tldr=["x"], how_to_apply="y")
    item = _item(tags_json=json.dumps(["agent_memory", "code_review"]))

    text = format_post(item, score=9, summary=summary)

    assert "🏷 #код_ревью #память_агента" in text


def test_format_post_rss_uses_prettified_feed_name_as_label():
    item = _item(source="rss", extra_json=json.dumps({"feed_name": "simon_willison"}))
    summary = Summary(overview="o", tldr=["x"], how_to_apply="y")
    text = format_post(item, score=5, summary=summary)
    assert "Simon Willison" in text


def test_format_post_includes_merged_duplicate_links_with_signals():
    item = _item(
        extra_json=json.dumps(
            {
                "merged": [
                    {
                        "source": "hf_papers",
                        "url": "https://huggingface.co/papers/2607.01904",
                        "upvotes": 42,
                    },
                    {
                        "source": "hackernews",
                        "url": "https://news.ycombinator.com/item?id=1",
                        "points": 100,
                    },
                ]
            }
        )
    )
    summary = Summary(overview="o", tldr=["x"], how_to_apply="y")
    text = format_post(item, score=7, summary=summary)

    assert '<a href="https://huggingface.co/papers/2607.01904">HF Papers (42' in text
    assert '<a href="https://news.ycombinator.com/item?id=1">HN (100 pts)</a>' in text


def test_format_post_ignores_source_native_url_suffixed_fields():
    """Регрессия: hackernews кладёт свои story_url/hn_discussion_url в extra —
    они не должны приниматься за смерженные дубликаты источников (были баги
    с лишними ссылками "story"/"hn_discussion" в реальном посте)."""
    item = _item(
        source="hackernews",
        url="https://example.com/story",
        extra_json=json.dumps(
            {
                "points": 10,
                "story_url": "https://example.com/story",
                "hn_discussion_url": "https://news.ycombinator.com/item?id=1",
            }
        ),
    )
    summary = Summary(overview="o", tldr=["x"], how_to_apply="y")
    text = format_post(item, score=3, summary=summary)

    links_line = text.strip().splitlines()[-1]
    assert links_line == '<a href="https://example.com/story">HN</a>'


def test_split_message_returns_single_chunk_when_under_limit():
    assert split_message("short text") == ["short text"]


def test_split_message_splits_on_block_boundaries_and_respects_limit():
    blocks = [f"block {i} " + "x" * 500 for i in range(20)]
    text = "\n\n".join(blocks)

    chunks = split_message(text, limit=2000)

    assert len(chunks) > 1
    assert all(len(chunk) <= 2000 for chunk in chunks)
    # ни один блок не потерялся и не разорван — чанки восстанавливают исходный текст
    assert "\n\n".join(chunks) == text


def test_split_message_default_limit_matches_telegram():
    assert TELEGRAM_MESSAGE_LIMIT == 4096


def test_format_digest_header_includes_topic_name_and_total():
    text = format_digest_header("AI Code Review", 39)
    assert "Дайджест: AI Code Review" in text
    assert "39" in text


def test_format_digest_tail_includes_score_per_item():
    tail_item = _item(
        title="Tail item",
        url="https://arxiv.org/abs/9999.99999",
        extra_json="{}",
        relevance=4,
    )

    text = format_digest_tail([tail_item])

    assert "Ещё 1 материалов:" in text
    assert "⭐ 4/10" in text
    assert '<a href="https://arxiv.org/abs/9999.99999">Tail item</a>' in text


def test_format_digest_tail_includes_tags_per_item():
    item = _item(relevance=8, tags_json=json.dumps(["agent_security"]))

    text = format_digest_tail([item])

    assert "🏷 #безопасность_агентов" in text


def test_format_digest_tail_lists_all_items_with_their_own_scores():
    items = [
        _item(title="A", url="https://a.example.com", extra_json="{}", relevance=8),
        _item(title="B", url="https://b.example.com", extra_json="{}", relevance=3),
    ]

    text = format_digest_tail(items)

    assert "Ещё 2 материалов:" in text
    assert "⭐ 8/10" in text
    assert "⭐ 3/10" in text
