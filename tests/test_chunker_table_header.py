from knowmcp.chunking.splitter import ChunkSplitter
from knowmcp.parsers.base import TextBlock


def test_table_header_repeated_in_every_chunk():
    # Long Markdown table: header + 12 data rows, split into multiple chunks
    header = "| Label | Value |\n|---|---|"
    rows = [f"| Row {i} | {i * 100} |" for i in range(1, 13)]
    text = "\n".join([header, *rows])
    block = TextBlock(
        text=text,
        metadata={
            "kind": "pdf_table",
            "table_header": header,
            "table_header_rows": 1,
            "table_columns": 2,
        },
    )
    splitter = ChunkSplitter(chunk_size=150, chunk_overlap=0)
    chunks = splitter.split_block(block)

    # Every chunk should start with the header
    assert len(chunks) >= 2
    for chunk in chunks:
        assert chunk.text.startswith(header)
        assert "|---|---|" in chunk.text

    # Part metadata and table_rows
    assert chunks[0].metadata["part"] == 0
    assert chunks[1].metadata["part"] == 1
    assert "table_rows" in chunks[0].metadata


def test_short_table_not_split():
    header = "| A | B |\n|---|---|"
    text = f"{header}\n| 1 | 2 |\n| 3 | 4 |"
    block = TextBlock(text=text, metadata={"table_header": header})
    splitter = ChunkSplitter(chunk_size=200, chunk_overlap=0)
    chunks = splitter.split_block(block)
    assert len(chunks) == 1
    assert chunks[0].text == text


def test_table_with_context_header():
    header = "| A | B |\n|---|---|"
    text = f"{header}\n| 1 | 2 |\n| 3 | 4 |\n| 5 | 6 |"
    block = TextBlock(
        text=text,
        metadata={
            "table_header": header,
            "table_context": {"unit": "千元", "currency": "人民币"},
        },
    )
    splitter = ChunkSplitter(chunk_size=60, chunk_overlap=0)
    chunks = splitter.split_block(block)
    # Each chunk should have context header + table header
    for chunk in chunks:
        assert "千元" in chunk.text
        assert "| A | B |" in chunk.text
        assert chunk.metadata.get("context_header")


def test_split_table_chunks_carry_their_own_labels():
    header = "| 项目 | 期末 | 期初 |\n|---|---|---|"
    rows = [f"| 行{i} | {i}00.00 | {i}0.00 |" for i in range(1, 13)]
    block = TextBlock(
        text="\n".join([header, *rows]),
        metadata={"kind": "pdf_table", "table_header": header,
                  "table_context": {"unit": "元"}},
    )
    chunks = ChunkSplitter(chunk_size=150, chunk_overlap=0).split_block(block)
    assert len(chunks) >= 2
    seen: list[str] = []
    for chunk in chunks:
        assert chunk.metadata["col_labels"] == ["期末", "期初"]
        labels = chunk.metadata["row_labels"]
        assert labels and all(f"| {label} |" in chunk.text for label in labels)
        seen.extend(labels)
    assert seen == [f"行{i}" for i in range(1, 13)]  # no row lost or repeated


def test_short_pdf_table_gets_labels():
    header = "| 项目 | 金额 |\n|---|---|"
    block = TextBlock(text=f"{header}\n| 合计 | 1,000.00 |",
                      metadata={"kind": "pdf_table", "table_header": header})
    [chunk] = ChunkSplitter(chunk_size=200, chunk_overlap=0).split_block(block)
    assert chunk.metadata["row_labels"] == ["合计"]
    assert chunk.metadata["col_labels"] == ["金额"]


def test_non_table_blocks_get_no_labels():
    block = TextBlock(text="| a | b |\n|---|---|\n| x | 1 |", metadata={"kind": "page"})
    [chunk] = ChunkSplitter(chunk_size=200, chunk_overlap=0).split_block(block)
    assert "row_labels" not in chunk.metadata
