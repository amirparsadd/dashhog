"""Inventory every pinned PostHog file and draft literal constants per language.

Python gets full AST generation in port.py. Rust, TypeScript/JavaScript and Go
get tree-sitter symbol/constant inventories plus Blood const drafts for plain
literals. SQL and everything else is inventoried by path and size. Files not
present in the sparse checkout are read from the pinned object store via
`git cat-file`; anything unreadable is counted missing, never silently skipped,
so a fixture-only checkout cannot pass for a full port. Every top-level
declaration is recorded: constants that cannot be drafted carry an explicit
unsupported reason that reaches the summary blockers.
"""
import hashlib
import json
import re
import subprocess
from pathlib import Path

import tree_sitter as ts
import tree_sitter_go
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust
import tree_sitter_typescript

ROOT = Path(__file__).resolve().parents[2]
REF = ROOT / ".reference/posthog"

GRAMMARS = {
    "python": ("function_definition", "class_definition"),
    "rust": ("function_item", "struct_item", "enum_item", "trait_item"),
    "typescript": ("function_declaration", "method_definition", "class_declaration",
                   "abstract_class_declaration", "interface_declaration", "enum_declaration"),
    "tsx": ("function_declaration", "method_definition", "class_declaration",
            "abstract_class_declaration", "interface_declaration", "enum_declaration"),
    "javascript": ("function_declaration", "method_definition", "class_declaration"),
    "go": ("function_declaration", "method_declaration", "type_declaration"),
}

_parsers = {}


def language(lang):
    if lang in ("typescript", "tsx"):
        mod = tree_sitter_typescript.language_tsx() if lang == "tsx" else tree_sitter_typescript.language_typescript()
    elif lang == "rust":
        mod = tree_sitter_rust.language()
    elif lang == "go":
        mod = tree_sitter_go.language()
    elif lang == "python":
        mod = tree_sitter_python.language()
    else:
        mod = tree_sitter_javascript.language()
    return ts.Language(mod)


def parser(lang):
    if lang not in _parsers:
        _parsers[lang] = ts.Parser(language(lang))
    return _parsers[lang]


def lang_of(path):
    if path.endswith((".py", ".pyi")):
        return "python"
    if path.endswith(".rs"):
        return "rust"
    if path.endswith(".tsx") or path.endswith(".jsx"):
        return "tsx"
    if path.endswith(".ts") or path.endswith(".mts") or path.endswith(".cts"):
        return "typescript"
    if path.endswith((".js", ".mjs", ".cjs")):
        return "javascript"
    if path.endswith(".go"):
        return "go"
    if path.endswith(".sql"):
        return "sql"
    return "other"


def category(path, lang):
    parts = path.split("/")
    name = parts[-1]
    if ("playwright" in parts or "test" in parts or "tests" in parts or "__tests__" in parts
            or name.startswith("test_") or name.startswith("test.") or name == "test.py"
            or name.endswith("_test.py") or name.endswith("_test.go")
            or ".test." in name or ".spec." in name):
        return "test"
    if parts[0] == "frontend" or (len(parts) > 2 and parts[0] == "products" and parts[2] == "frontend"):
        # Browser app: served as-is by the Blood static server (see README).
        return "web-retain"
    if lang == "sql":
        return "sql-target"
    if lang != "other":
        return "blood-target"
    return "other"


def text(node, data):
    return data[node.start_byte:node.end_byte].decode("utf-8", "replace")


def named(node, data):
    value = node.child_by_field_name("name")
    if value is not None:
        return text(value, data)
    candidates = list(node.children)
    for child in candidates:  # e.g. Go type_declaration -> type_spec -> name
        inner = child.child_by_field_name("name") if child.type == "type_spec" else None
        if inner is not None:
            return text(inner, data)
    for child in candidates:
        if child.type in ("identifier", "type_identifier", "field_identifier", "property_identifier"):
            return text(child, data)
    return ""


def walk(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def string_body(node, data):
    """Joined literal string body, or None if escapes/interpolation need review."""
    parts = []
    for child in node.children:
        if child.type in ("string_content", "string_fragment", "interpreted_string_literal_content"):
            parts.append(text(child, data))
        elif child.type in ("escape_sequence", "interpolation", "template_substitution"):
            return None
        elif child.type in ('"', "'"):  # quote delimiters
            continue
        elif child.type == "string":
            parts.append(text(child, data))
    return "".join(parts)


def parse_int(raw):
    digits = raw.replace("_", "")
    digits = re.sub(r"(usize|isize|u8|u16|u32|u64|u128|i8|i16|i32|i64|i128)$", "", digits)
    if digits.endswith("n"):  # JS BigInt
        digits = digits[:-1]
    try:
        if digits.lower().startswith("0x"):
            return int(digits, 16)
        if digits.lower().startswith("0b"):
            return int(digits, 2)
        if digits.lower().startswith("0o"):
            return int(digits, 8)
        if len(digits) > 1 and digits.startswith("0") and digits.isdigit():
            return None  # legacy octal ambiguity (JS 077): never guess
        return int(digits)
    except ValueError:
        return None


def literal_value(node, data):
    """(kind, value, reason) for a literal node; reason set when not draftable."""
    if node is None:
        return None, None, "no value"
    if node.type == "expression_list" and len(node.children) == 1:
        node = node.children[0]
    if node.type == "unary_expression":
        op = text(node, data)[:1]
        operand = node.children[-1] if node.children else None
        kind, value, reason = literal_value(operand, data)
        if kind == "int" and value is not None and op in "+-":
            return "int", value if op == "+" else -value, None
        return None, None, "unary expression"
    kind = node.type
    raw = text(node, data)
    if kind == "boolean_literal":
        return "bool", raw == "true", None
    if kind in ("true", "false"):
        return "bool", kind == "true", None
    if kind == "identifier" and raw in ("true", "false"):
        return "bool", raw == "true", None
    if kind in ("string", "string_literal", "interpreted_string_literal"):
        body = string_body(node, data)
        if body is None:
            return "str", None, "escapes/interpolation"
        if not body.isascii() or not body.isprintable():
            return "str", None, "non-ascii/control characters"
        return "str", body, None
    if kind in ("raw_string_literal",):
        return "str", None, "raw string"
    if kind == "template_string":
        return "str", None, "template string"
    if kind in ("integer_literal", "int_literal", "integer", "number"):
        if kind == "number" and re.search(r"[.eE]", raw):
            return "float", None, "float"
        value = parse_int(raw)
        return "int", value, (None if value is not None else "unparseable integer")
    if kind in ("float_literal", "float"):
        return "float", None, "float"
    if kind in ("char_literal", "rune_literal"):
        return None, None, "char/rune literal"
    return None, None, "non-literal value: " + kind


def draft_blocker(kind, value, name):
    """None if a Blood const can be drafted, else the explicit reason."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name or ""):
        return "invalid name"
    if kind == "str":
        return None if isinstance(value, str) else "string needs review"
    if kind == "int":
        if value is None:
            return "unparseable integer"
        return None if 0 <= value <= 2**64 - 1 else "integer out of u64 range"
    if kind == "bool":
        return None if isinstance(value, bool) else "bool needs review"
    return "unsupported kind: " + str(kind)


def const_draft(path, line, col, ordinal, name, kind, value):
    if draft_blocker(kind, value, name) is not None:
        return None
    suffix = hashlib.sha256(f"{path}:{line}:{col}:{ordinal}:{name}".encode()).hexdigest()[:16]
    blood_name = f"{name[:100]}_{suffix}"  # Blood identifiers are capped at 128 bytes
    if kind == "str":
        blood_name = blood_name.upper()
        return f"pub const {blood_name}: str = {json.dumps(value).replace('$', '$$')}"
    if kind == "int":
        return f"pub const {blood_name}: u64 = {value}"
    return f"pub const {blood_name}: bool = {str(value).lower()}"


def is_top_level(node):
    parent = node.parent
    while parent is not None and parent.type in ("export_statement", "lexical_declaration", "variable_declaration", "expression_statement"):
        parent = parent.parent
    return parent is not None and parent.type in ("source_file", "program", "module", "file")


def add_constant(constants, node, name_node, value_node, data):
    name = text(name_node, data)
    kind, value, reason = literal_value(value_node, data)
    if reason is None:
        reason = draft_blocker(kind, value, name) or ""
    shown = value[:200] + "…" if isinstance(value, str) and len(value) > 200 else value
    constants.append([name, node.start_point[0] + 1, kind, shown, reason,
                      node.start_point[1] + 1, value if isinstance(value, (str, int, bool)) or value is None else None])


def extract(lang, root, data):
    symbols, constants = [], []
    fn_types = GRAMMARS[lang]
    for node in walk(root):
        if node.type in fn_types:
            name = named(node, data)
            if name:
                symbols.append([name, node.start_point[0] + 1, node.type])
        if lang == "rust" and node.type in ("const_item", "static_item") and is_top_level(node):
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                add_constant(constants, node, name_node, node.child_by_field_name("value"), data)
        elif lang in ("typescript", "tsx", "javascript") and node.type == "variable_declarator":
            name_node = node.child_by_field_name("name")
            if name_node is None or name_node.type != "identifier":
                continue
            value_node = node.child_by_field_name("value")
            if value_node is not None and value_node.type in ("arrow_function", "function_expression", "function"):
                symbols.append([text(name_node, data), node.start_point[0] + 1, "arrow_function"])
            if is_top_level(node):
                add_constant(constants, node, name_node, value_node, data)
        elif lang == "typescript" and node.type == "enum_member":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                add_constant(constants, node, name_node, node.child_by_field_name("value"), data)
        elif lang == "go" and node.type == "const_spec":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                add_constant(constants, node, name_node, node.child_by_field_name("value"), data)
        elif lang == "python" and node.type in ("assignment", "expression_statement") and is_top_level(node):
            lhs = node.child_by_field_name("left") or (node.children[0] if node.children else None)
            rhs = node.child_by_field_name("right") or (node.children[-1] if node.children else None)
            if lhs is not None and lhs.type == "identifier" and rhs is not None:
                add_constant(constants, node, lhs, rhs, data)
    return symbols, constants


_batch = None


def git_bytes(oid):
    """Blob content from the pinned object store, for files outside the sparse checkout."""
    global _batch
    for attempt in (0, 1):
        try:
            if _batch is None or _batch.poll() is not None:
                _batch = subprocess.Popen(["git", "-C", str(REF), "cat-file", "--batch"],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            _batch.stdin.write((oid + "\n").encode())
            _batch.stdin.flush()
            header = _batch.stdout.readline().decode().split()
            if not header:
                raise EOFError("git cat-file closed stdout")
            if header[0] != oid:
                raise ValueError(f"git cat-file header mismatch: {header[0]} != {oid}")
            if len(header) < 3 and header[1:2] == ["missing"]:
                return None
            if len(header) < 3:
                raise ValueError("malformed git cat-file header: " + " ".join(header))
            size = int(header[2])
            chunks, remaining = [], size
            while remaining:
                chunk = _batch.stdout.read(remaining)
                if not chunk:
                    raise EOFError("git cat-file short read")
                chunks.append(chunk)
                remaining -= len(chunk)
            _batch.stdout.read(1)  # trailing LF
            return b"".join(chunks)
        except (BrokenPipeError, OSError):
            _batch = None
            if attempt:
                raise
    return None


def parse_entry(item):
    path, oid = item
    lang = lang_of(path)
    record = dict(path=path, blob=oid, lang=lang, category=category(path, lang),
                  present=False, source=None, bytes=0, lines=0, symbols=[], constants=[],
                  parse_error=False, error=None, drafted=0, unsupported={})
    try:
        return _parse_entry(record, item)
    except Exception as exc:  # per-file isolation: one bad file must not abort the scan
        record["error"] = f"{type(exc).__name__}: {exc}"
        return record, []


def _parse_entry(record, item):
    path, oid = item
    lang = record["lang"]
    file = REF / path
    if file.is_symlink():
        return record, []
    if file.is_file():
        data = file.read_bytes()
        record["source"] = "file"
    else:
        data = git_bytes(oid)
        if data is None:
            return record, []
        record["source"] = "git"
    if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != oid:
        raise ValueError(f"Source differs from pin: {path}")
    record["present"] = True
    record["bytes"] = len(data)
    record["lines"] = data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)
    if lang not in GRAMMARS:
        return record, []
    root = parser(lang).parse(data).root_node
    record["parse_error"] = bool(root.has_error)
    if record["parse_error"]:
        record["unsupported"] = {"parse error": 1}
        return record, []
    symbols, constants = extract(lang, root, data)
    record["symbols"] = symbols
    drafts = []
    seen = set()
    for ordinal, (name, line, kind, shown, reason, col, value) in enumerate(constants):
        record["constants"].append([name, line, kind, shown, reason])
        draft = None
        if record["category"] == "blood-target" and not reason:
            draft = const_draft(path, line, col, ordinal, name, kind, value)
        if draft and draft.split(" =")[0] not in seen:
            seen.add(draft.split(" =")[0])
            drafts.append(f"// {path}:{line} {name}\n" + draft)
            record["drafted"] += 1
        elif record["category"] == "blood-target":
            key = reason or "duplicate draft name"
            record["unsupported"][key] = record["unsupported"].get(key, 0) + 1
    return record, drafts
