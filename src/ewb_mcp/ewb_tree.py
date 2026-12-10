"""Lossless parser and serializer for decoded Electronics Workbench 5.x circuit trees.

Grammar observed across all 102 sample files in EWB 5.12:
  block := IDENT '{' (block | field)* '}'
  field := IDENT type_tag value*
  type_tag := ('i' | 'r' | 'R' | 'A') (':' INT)?

Notes:
  - Quoted strings (type 'R' or 'A') may span multiple consecutive quoted literals
    representing embedded newlines, e.g.:
        SerialNo R "\"RBS-1999-RBS\""
          ""
  - Type 'A' (and occasionally 'R') may carry an unquoted literal `0` representing a
    null string pointer (e.g. `Source1 A 0`).
  - Array fields with count 0 (e.g. `i:0`) carry zero elements.
  - Sibling blocks frequently repeat names (`Comp`, `ExtComp`, `Instrument`, `wire`,
    `Model`), so child order is always preserved as a list.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Literal, Union

ScalarType = Literal["i", "r", "R", "A"]


class EWBTreeParseError(ValueError):
    """Raised when a decoded .ewb circuit body cannot be parsed."""


@dataclasses.dataclass
class EWBField:
    """Typed leaf property inside an EWB block."""

    name: str
    kind: ScalarType
    value: Any  # int, float, str, None (for A 0), or list[int|float|str]
    is_array: bool = False

    def format_lines(self, indent: int = 0) -> list[str]:
        pad = "  " * indent
        if self.is_array:
            items = self.value if isinstance(self.value, list) else list(self.value)
            if self.kind == "i":
                formatted = " ".join(str(int(v)) for v in items)
            elif self.kind == "r":
                formatted = " ".join(_format_real(v) for v in items)
            else:
                formatted = " ".join(_format_string_single(v) for v in items)
            if formatted:
                return [f"{pad}{self.name} {self.kind}:{len(items)} {formatted} "]
            return [f"{pad}{self.name} {self.kind}:0 "]

        if self.kind == "i":
            return [f"{pad}{self.name} i {int(self.value)} "]
        if self.kind == "r":
            return [f"{pad}{self.name} r {_format_real(self.value)} "]

        # String types 'R' or 'A'
        if self.value is None:
            return [f"{pad}{self.name} {self.kind} 0 "]
        text = str(self.value)
        if "\n" not in text:
            return [f"{pad}{self.name} {self.kind} {_quote_ewb_string(text)} "]
        parts = text.split("\n")
        lines = [f"{pad}{self.name} {self.kind} {_quote_ewb_string(parts[0])}"]
        cont_pad = "  " * (indent + 1)
        for p in parts[1:-1]:
            lines.append(f"{cont_pad}{_quote_ewb_string(p)}")
        lines.append(f"{cont_pad}{_quote_ewb_string(parts[-1])} ")
        return lines


@dataclasses.dataclass
class EWBBlock:
    """Named brace-delimited block inside an EWB circuit tree."""

    name: str
    children: list[Union["EWBBlock", EWBField]] = dataclasses.field(default_factory=list)

    def blocks(self, name: str | None = None) -> list["EWBBlock"]:
        return [
            c
            for c in self.children
            if isinstance(c, EWBBlock) and (name is None or c.name == name)
        ]

    def fields(self, name: str | None = None) -> list[EWBField]:
        return [
            c
            for c in self.children
            if isinstance(c, EWBField) and (name is None or c.name == name)
        ]

    def get_block(self, name: str) -> "EWBBlock | None":
        for c in self.children:
            if isinstance(c, EWBBlock) and c.name == name:
                return c
        return None

    def get_field(self, name: str) -> EWBField | None:
        for c in self.children:
            if isinstance(c, EWBField) and c.name == name:
                return c
        return None

    def get_value(self, name: str, default: Any = None) -> Any:
        f = self.get_field(name)
        return f.value if f is not None else default

    def set_field(
        self,
        name: str,
        kind: ScalarType,
        value: Any,
        is_array: bool = False,
    ) -> EWBField:
        existing = self.get_field(name)
        if existing is not None:
            existing.kind = kind
            existing.value = value
            existing.is_array = is_array
            return existing
        field = EWBField(name=name, kind=kind, value=value, is_array=is_array)
        self.children.append(field)
        return field

    def ensure_block(self, name: str) -> "EWBBlock":
        existing = self.get_block(name)
        if existing is not None:
            return existing
        blk = EWBBlock(name=name)
        self.children.append(blk)
        return blk

    def serialize(self, indent: int = 0, newline: str = "\r\n") -> str:
        lines = self._format_lines(indent)
        return newline.join(lines) + newline

    def _format_lines(self, indent: int) -> list[str]:
        pad = "  " * indent
        out = [f"{pad}{self.name} ", f"{pad}{{ "]
        for child in self.children:
            if isinstance(child, EWBBlock):
                out.extend(child._format_lines(indent + 1))
            else:
                out.extend(child.format_lines(indent + 1))
        out.append(f"{pad}}}")
        return out


def _format_real(val: float | int) -> str:
    f = float(val)
    if f == 0.0:
        return "0"
    # Match EWB's C %g formatting cleanly
    return f"{f:.12g}"


def _quote_ewb_string(s: str) -> str:
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _format_string_single(val: Any) -> str:
    if val is None:
        return "0"
    return _quote_ewb_string(str(val))


# ---------------------------------------------------------------------------
# Tokenizer & Recursive-Descent Parser
# ---------------------------------------------------------------------------

class _Tokenizer:
    __slots__ = ("text", "n", "pos")

    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.pos = 0

    def skip_ws(self) -> None:
        text = self.text
        n = self.n
        pos = self.pos
        while pos < n and text[pos] in " \t\r\n\x1a":
            pos += 1
        self.pos = pos

    def peek_char(self) -> str:
        self.skip_ws()
        return self.text[self.pos] if self.pos < self.n else ""

    def read_token(self) -> str:
        self.skip_ws()
        if self.pos >= self.n:
            return ""
        ch = self.text[self.pos]
        if ch in "{}":
            self.pos += 1
            return ch
        if ch == '"':
            return self._read_quoted_raw()
        start = self.pos
        while self.pos < self.n and self.text[self.pos] not in " \t\r\n{}\x1a":
            self.pos += 1
        return self.text[start : self.pos]

    def _read_quoted_raw(self) -> str:
        """Read a single quoted string literal, returning the unescaped contents."""
        assert self.text[self.pos] == '"'
        self.pos += 1
        chars: list[str] = []
        n = self.n
        text = self.text
        while self.pos < n:
            ch = text[self.pos]
            if ch == "\\":
                self.pos += 1
                if self.pos < n:
                    chars.append(text[self.pos])
                    self.pos += 1
                continue
            if ch == '"':
                self.pos += 1
                return "".join(chars)
            chars.append(ch)
            self.pos += 1
        raise EWBTreeParseError(f"Unterminated quoted string near offset {self.pos}")

    def read_string_value(self) -> str | None:
        """Read a string field value: either unquoted `0` (NULL) or 1+ quoted lines."""
        self.skip_ws()
        if self.pos >= self.n:
            raise EWBTreeParseError("Unexpected EOF while reading string value")
        ch = self.text[self.pos]
        if ch == '"':
            parts = [self._read_quoted_raw()]
            # EWB splits multi-line strings into consecutive quoted literals on following lines.
            while self.peek_char() == '"':
                parts.append(self._read_quoted_raw())
            return "\n".join(parts)
        tok = self.read_token()
        if tok == "0":
            return None
        return tok


def parse_ewb_tree(body: str) -> EWBBlock:
    """Parse a decoded .ewb circuit body text into its root EWBBlock."""
    tz = _Tokenizer(body)
    root_name = tz.read_token()
    if not root_name or root_name in "{}":
        raise EWBTreeParseError(f"Expected root block name, got {root_name!r}")
    brace = tz.read_token()
    if brace != "{":
        raise EWBTreeParseError(f"Expected '{{' after root {root_name!r}, got {brace!r}")
    return _parse_block_contents(tz, root_name)


def _parse_block_contents(tz: _Tokenizer, block_name: str) -> EWBBlock:
    children: list[EWBBlock | EWBField] = []
    while True:
        ch = tz.peek_char()
        if not ch:
            raise EWBTreeParseError(f"Unexpected EOF inside block {block_name!r}")
        if ch == "}":
            tz.read_token()
            return EWBBlock(name=block_name, children=children)

        name = tz.read_token()
        if name in ("{", "}"):
            raise EWBTreeParseError(f"Unexpected token {name!r} inside block {block_name!r}")

        nxt = tz.peek_char()
        if nxt == "{":
            tz.read_token()
            children.append(_parse_block_contents(tz, name))
            continue

        # Otherwise parse typed field: <type_tag> <values...>
        type_spec = tz.read_token()
        if ":" in type_spec:
            kind_str, count_str = type_spec.split(":", 1)
            is_array = True
            count = int(count_str)
        else:
            kind_str = type_spec
            is_array = False
            count = 1

        if kind_str not in ("i", "r", "R", "A"):
            raise EWBTreeParseError(
                f"Unknown field type {type_spec!r} for field {name!r} in {block_name!r}"
            )
        kind: ScalarType = kind_str  # type: ignore[assignment]

        if is_array:
            vals: list[Any] = []
            for _ in range(count):
                if kind == "i":
                    vals.append(int(tz.read_token()))
                elif kind == "r":
                    vals.append(float(tz.read_token()))
                else:
                    vals.append(tz.read_string_value())
            children.append(EWBField(name=name, kind=kind, value=vals, is_array=True))
        else:
            if kind == "i":
                val: Any = int(tz.read_token())
            elif kind == "r":
                val = float(tz.read_token())
            else:
                val = tz.read_string_value()
            children.append(EWBField(name=name, kind=kind, value=val, is_array=False))
