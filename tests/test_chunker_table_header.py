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
