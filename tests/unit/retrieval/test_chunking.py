from autobot_flow.retrieval.chunking import chunk_document

MD = (
    "# Refunds\n\nCustomers may request a refund within 30 days.\n\n"
    "## Late requests\n\nAfter 30 days a refund needs manager approval.\n"
)


def test_markdown_sections_headings_and_lines() -> None:
    chunks = chunk_document("refunds.md", MD, "markdown", max_chars=1200, overlap_chars=0)
    assert [c.id for c in chunks] == ["refunds.md#1", "refunds.md#2"]
    assert chunks[0].heading == "Refunds"
    assert chunks[1].heading == "Refunds > Late requests"
    assert chunks[1].text == "After 30 days a refund needs manager approval."
    assert (chunks[1].start_line, chunks[1].end_line) == (7, 7)


def test_heading_levels_pop_and_fences_hide_headings() -> None:
    text = "# A\n\n## B\n\nb\n\n# C\n\nc\n\n```\n# not a heading\n\nstill code\n```\n"
    chunks = chunk_document("a.md", text, "markdown", max_chars=1200, overlap_chars=0)
    assert [c.heading for c in chunks] == ["A > B", "C"]
    assert "# not a heading\n\nstill code" in chunks[1].text
    assert (
        chunk_document("a.md", "# T #\n\nx", "markdown", max_chars=500, overlap_chars=0)[0].heading
        == "T"
    )


def test_text_files_have_no_headings() -> None:
    text = "# not a heading\n\nbody"
    chunks = chunk_document("a.txt", text, "text", max_chars=500, overlap_chars=0)
    assert chunks[0].heading == "" and chunks[0].text == "# not a heading\n\nbody"


def test_packing_overlap_and_limit() -> None:
    para = [f"word{i} " * 10 for i in range(12)]
    text = "\n\n".join(p.strip() for p in para)
    chunks = chunk_document("a.txt", text, "text", max_chars=300, overlap_chars=120)
    assert len(chunks) > 1
    assert all(len(c.text) <= 300 for c in chunks)
    first_tail = chunks[0].text.split("\n\n")[-1]
    assert first_tail in chunks[1].text  # overlap carries the last paragraph


def test_overlap_is_dropped_when_the_next_paragraph_needs_the_room() -> None:
    text = "\n\n".join(["a" * 90, "b" * 90, "c" * 190])
    chunks = chunk_document("a.txt", text, "text", max_chars=200, overlap_chars=100)
    assert [c.text for c in chunks] == ["a" * 90 + "\n\n" + "b" * 90, "c" * 190]


def test_oversize_paragraph_splits_on_sentences_then_hard() -> None:
    sentences = " ".join(f"Sentence number {i} ends here." for i in range(40))
    chunks = chunk_document("a.txt", sentences, "text", max_chars=200, overlap_chars=0)
    assert all(len(c.text) <= 200 for c in chunks)
    assert chunks[0].text.endswith(".")
    blob = "x" * 1000
    hard = chunk_document("b.txt", blob, "text", max_chars=200, overlap_chars=0)
    assert [len(c.text) for c in hard] == [200] * 5


def test_long_sentences_split_on_words() -> None:
    words = " ".join(f"w{i}" for i in range(200))
    chunks = chunk_document("a.txt", words, "text", max_chars=200, overlap_chars=0)
    assert all(len(c.text) <= 200 for c in chunks) and len(chunks) > 1
    assert " ".join(c.text for c in chunks) == words
    mixed = "short. " + "y" * 450 + " tail words here. " + "z" * 30
    pieces = chunk_document("m.txt", mixed, "text", max_chars=200, overlap_chars=0)
    assert all(len(c.text) <= 200 for c in pieces)
    assert "y" * 200 in pieces[0].text + pieces[1].text


def test_html_has_no_line_numbers_and_empty_text_has_no_chunks() -> None:
    c = chunk_document("p.html", "<h1>A</h1><p>b</p>", "html", max_chars=500, overlap_chars=0)
    assert c[0].start_line is None and c[0].heading == "A"
    assert chunk_document("e.md", "  \n\n ", "markdown", max_chars=500, overlap_chars=0) == []


def test_chunks_are_deterministic_and_cover_every_paragraph() -> None:
    text = "\n\n".join(f"paragraph {i} " + "y" * 90 for i in range(30))
    a = chunk_document("d.txt", text, "text", max_chars=400, overlap_chars=100)
    assert a == chunk_document("d.txt", text, "text", max_chars=400, overlap_chars=100)
    joined = "\n".join(c.text for c in a)
    assert all(f"paragraph {i} " in joined for i in range(30))
    assert all(len(c.text) <= 400 for c in a)


def test_edge_shapes() -> None:
    lead = chunk_document("a.txt", "short " + "y" * 450, "text", max_chars=200, overlap_chars=0)
    assert [len(c.text) for c in lead] == [5, 200, 200, 50]
    lone = chunk_document(
        "a.txt", "a" * 90 + "\n\n" + "c" * 190, "text", max_chars=200, overlap_chars=100
    )
    assert [c.text for c in lone] == ["a" * 90, "c" * 190]
    tidy = chunk_document("a.txt", "One. Two.", "text", max_chars=200, overlap_chars=0)
    assert [c.text for c in tidy] == ["One. Two."]
