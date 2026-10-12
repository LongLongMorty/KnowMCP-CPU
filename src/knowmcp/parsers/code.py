from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..models import ContentType
from .base import Parser, TextBlock, read_text


@dataclass(frozen=True)
class _LangConfig:
    name: str
    module: str
    functions: frozenset[str] = field(default_factory=frozenset)
    classes: frozenset[str] = field(default_factory=frozenset)
    imports: frozenset[str] = field(default_factory=frozenset)
    body_field: str = "body"


_LANGUAGES: dict[str, _LangConfig] = {
    ".py": _LangConfig(
        name="python",
        module="tree_sitter_python",
        functions=frozenset({"function_definition", "decorated_definition"}),
        classes=frozenset({"class_definition"}),
        imports=frozenset({"import_statement", "import_from_statement"}),
    ),
    ".pyi": _LangConfig(
        name="python",
        module="tree_sitter_python",
        functions=frozenset({"function_definition", "decorated_definition"}),
        classes=frozenset({"class_definition"}),
        imports=frozenset({"import_statement", "import_from_statement"}),
    ),
    ".go": _LangConfig(
        name="go",
        module="tree_sitter_go",
        functions=frozenset({"function_declaration", "method_declaration"}),
        classes=frozenset({"type_declaration"}),
        imports=frozenset({"import_declaration"}),
    ),
    ".cpp": _LangConfig(
        name="cpp",
        module="tree_sitter_cpp",
        functions=frozenset({"function_definition"}),
        classes=frozenset({"class_specifier", "struct_specifier"}),
        imports=frozenset({"preproc_include", "using_declaration", "namespace_definition"}),
    ),
    ".cc": _LangConfig(
        name="cpp",
        module="tree_sitter_cpp",
        functions=frozenset({"function_definition"}),
        classes=frozenset({"class_specifier", "struct_specifier"}),
        imports=frozenset({"preproc_include", "using_declaration", "namespace_definition"}),
    ),
    ".cxx": _LangConfig(
        name="cpp",
        module="tree_sitter_cpp",
        functions=frozenset({"function_definition"}),
        classes=frozenset({"class_specifier", "struct_specifier"}),
        imports=frozenset({"preproc_include", "using_declaration", "namespace_definition"}),
    ),
    ".hpp": _LangConfig(
        name="cpp",
        module="tree_sitter_cpp",
        functions=frozenset({"function_definition"}),
        classes=frozenset({"class_specifier", "struct_specifier"}),
        imports=frozenset({"preproc_include", "using_declaration", "namespace_definition"}),
    ),
    ".h": _LangConfig(
        name="cpp",
        module="tree_sitter_cpp",
        functions=frozenset({"function_definition"}),
        classes=frozenset({"class_specifier", "struct_specifier"}),
        imports=frozenset({"preproc_include", "using_declaration", "namespace_definition"}),
    ),
    ".hxx": _LangConfig(
        name="cpp",
        module="tree_sitter_cpp",
        functions=frozenset({"function_definition"}),
        classes=frozenset({"class_specifier", "struct_specifier"}),
        imports=frozenset({"preproc_include", "using_declaration", "namespace_definition"}),
    ),
}


class CodeParser(Parser):
    """AST-aware code chunker built on tree-sitter.

    Supports Python, Go and C++. Emits:

    - a file-context block (imports / includes) for orientation,
    - a class/type header block,
    - one block per function/method, prefixed with a context header that
      carries the file, language, symbol and enclosing class.

    If a grammar package is missing, the whole file is emitted as a single
    block and the generic splitter takes over.
    """

    content_type = ContentType.CODE
    extensions = frozenset(_LANGUAGES)

    def __init__(self, max_block_chars: int = 8000) -> None:
        self._max_block_chars = max_block_chars
        self._local = threading.local()

    def parse(self, path: Path) -> list[TextBlock]:
        config = _LANGUAGES.get(path.suffix.lower())
        source = read_text(path)
        if config is None:
            return [TextBlock(text=source, metadata=self._base_metadata(path, None))]

        tree = self._parse_source(config, source)
        if tree is None:
            return [TextBlock(text=source, metadata=self._base_metadata(path, config))]

        source_bytes = source.encode("utf-8")
        blocks: list[TextBlock] = []

        context = self._collect_context(tree.root_node, config, source_bytes)
        if context:
            blocks.append(
                TextBlock(
                    text=context,
                    metadata={"lang": config.name, "kind": "file_context"},
                )
            )

        self._walk(tree.root_node, config, source_bytes, path, blocks, enclosing=None)
        if not blocks:
            blocks.append(
                TextBlock(text=source, metadata=self._base_metadata(path, config))
            )
        return blocks

    def _parse_source(self, config: _LangConfig, source: str):
        parser = self._get_parser(config)
        if parser is None:
            return None
        return parser.parse(source.encode("utf-8"))

    def _get_parser(self, config: _LangConfig):
        parsers: dict[str, Any] = getattr(self._local, "parsers", None)
        if parsers is None:
            parsers = {}
            self._local.parsers = parsers
        if config.name not in parsers:
            parsers[config.name] = self._build_parser(config)
        return parsers[config.name]

    @staticmethod
    def _build_parser(config: _LangConfig):
        try:
            import importlib

            from tree_sitter import Language
            from tree_sitter import Parser as TSParser

            module = importlib.import_module(config.module)
            language = Language(module.language())
            parser = TSParser(language)
            return parser
        except Exception:  # noqa: BLE001
            return None

    def _walk(
        self,
        node,
        config: _LangConfig,
        source_bytes: bytes,
        path: Path,
        blocks: list[TextBlock],
        enclosing: str | None,
    ) -> None:
        kind = self._definition_kind(node, config)
        if kind == "function":
            self._emit(node, config, source_bytes, path, blocks, enclosing, "function")
            return
        if kind == "class":
            inner = self._unwrap(node, config)
            name = self._find_name(inner or node, config) or "?"
            if self._contains_function(inner or node, config):
                self._emit_class_header(node, inner or node, config, source_bytes, path, blocks, enclosing)
                body = (inner or node).child_by_field_name(config.body_field)
                container = body if body is not None else (inner or node)
                for child in container.named_children:
                    self._walk(child, config, source_bytes, path, blocks, name)
            else:
                self._emit(node, config, source_bytes, path, blocks, enclosing, "class")
            return
        for child in node.named_children:
            self._walk(child, config, source_bytes, path, blocks, enclosing)

    def _definition_kind(self, node, config: _LangConfig) -> str | None:
        if node.type == "decorated_definition":
            inner = self._unwrap(node, config)
            if inner is not None and inner.type in config.classes:
                return "class"
            if inner is not None and inner.type in config.functions:
                return "function"
            return None
        if node.type in config.functions:
            return "function"
        if node.type in config.classes:
            return "class"
        return None

    @staticmethod
    def _unwrap(node, config: _LangConfig):
        if node.type != "decorated_definition":
            return node
        for child in node.named_children:
            if child.type in config.functions or child.type in config.classes:
                return child
        return node

    @staticmethod
    def _contains_function(node, config: _LangConfig) -> bool:
        stack = list(node.named_children)
        while stack:
            current = stack.pop()
            if current.type in config.functions:
                return True
            stack.extend(current.named_children)
        return False

    def _find_name(self, node, config: _LangConfig, depth: int = 0) -> str | None:
        if depth > 6:
            return None
        direct = node.child_by_field_name("name")
        if direct is not None:
            return direct.text.decode("utf-8", errors="replace")
        for child in node.named_children:
            if child.type in {"identifier", "type_identifier", "field_identifier"}:
                return child.text.decode("utf-8", errors="replace")
            nested = self._find_name(child, config, depth + 1)
            if nested:
                return nested
        return None

    def _go_receiver(self, node) -> str | None:
        receiver = node.child_by_field_name("receiver")
        if receiver is None:
            return None
        for parameter in receiver.named_children:
            type_node = parameter.child_by_field_name("type")
            if type_node is not None:
                return self._type_name(type_node)
        return None

    @staticmethod
    def _type_name(node) -> str:
        if node.type in {"type_identifier", "identifier", "field_identifier"}:
            return node.text.decode("utf-8", errors="replace")
        for child in node.named_children:
            name = CodeParser._type_name(child)
            if name:
                return name
        return node.text.decode("utf-8", errors="replace").strip("*& ")

    def _emit(
        self,
        node,
        config: _LangConfig,
        source_bytes: bytes,
        path: Path,
        blocks: list[TextBlock],
        enclosing: str | None,
        kind: str,
    ) -> None:
        text = source_bytes[node.start_byte : node.end_byte].decode(
            "utf-8", errors="replace"
        )
        name = self._find_name(node, config) or "?"
        if config.name == "go" and node.type == "method_declaration":
            enclosing = self._go_receiver(node) or enclosing
        symbol = f"{enclosing}.{name}" if enclosing else name
        header = f"# file: {path.name} | lang: {config.name} | {kind}: {symbol}\n"
        metadata = {
            "lang": config.name,
            "kind": kind,
            "symbol": symbol,
            "enclosing": enclosing,
            "start_line": node.start_point[0] + 1,
            "end_line": node.end_point[0] + 1,
        }
        blocks.append(TextBlock(text=header + text, metadata=metadata))

    def _emit_class_header(
        self,
        node,
        inner,
        config: _LangConfig,
        source_bytes: bytes,
        path: Path,
        blocks: list[TextBlock],
        enclosing: str | None,
    ) -> None:
        body = inner.child_by_field_name(config.body_field)
        end = body.start_byte if body is not None else inner.end_byte
        header_text = source_bytes[node.start_byte : end].decode(
            "utf-8", errors="replace"
        ).rstrip()
        if not header_text.strip():
            return
        name = self._find_name(inner, config) or "?"
        symbol = f"{enclosing}.{name}" if enclosing else name
        header = f"# file: {path.name} | lang: {config.name} | class: {symbol}\n"
        metadata = {
            "lang": config.name,
            "kind": "class",
            "symbol": symbol,
            "enclosing": enclosing,
            "start_line": node.start_point[0] + 1,
            "end_line": inner.start_point[0] + 1,
        }
        blocks.append(TextBlock(text=header + header_text, metadata=metadata))

    def _collect_context(
        self, root, config: _LangConfig, source_bytes: bytes
    ) -> str | None:
        snippets: list[str] = []
        for child in root.named_children:
            if child.type in config.imports:
                snippets.append(
                    source_bytes[child.start_byte : child.end_byte].decode(
                        "utf-8", errors="replace"
                    )
                )
        if not snippets:
            return None
        text = "\n".join(snippets)
        if len(text) > self._max_block_chars:
            text = text[: self._max_block_chars]
        return f"# file context | lang: {config.name}\n{text}"

    @staticmethod
    def _base_metadata(path: Path, config: _LangConfig | None) -> dict[str, Any]:
        return {"lang": config.name if config else path.suffix.lstrip("."), "kind": "file"}
