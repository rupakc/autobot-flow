from autobot_flow.retrieval.text import html_to_text, normalize, tokenize


def test_normalize() -> None:
    assert normalize("a\r\nb\rc\x00d e\tf") == "a\nb\ncd e\tf"
    assert normalize("Ａ") == "A"  # noqa: RUF001 - full-width A, NFKC


def test_tokenize() -> None:
    assert tokenize("Refund-Window: 30 days! Straße") == [
        "refund",
        "window",
        "30",
        "days",
        "strasse",
    ]
    assert tokenize("x" * 65) == []
    assert tokenize("x" * 64) == ["x" * 64]
    assert tokenize("a ___ b") == ["a", "b"]
    assert tokenize("") == []


def test_html_to_text_drops_script_and_keeps_headings() -> None:
    html = "<html><style>p{}</style><h1>Title</h1><p>Hello <b>there</b></p><script>x=1</script>"
    out = html_to_text(html)
    assert "# Title" in out and "Hello there" in out and "x=1" not in out and "p{}" not in out


def test_html_blocks_and_entities() -> None:
    out = html_to_text("<h2>A &amp; B</h2><p>one<br>two</p><ul><li>x</li><li>y</li></ul></div>")
    assert out.startswith("## A & B")
    assert "one\ntwo" in out
    assert "x\n\ny" in out
    assert "\n\n\n" not in out
    assert html_to_text("</script>text") == "text"
