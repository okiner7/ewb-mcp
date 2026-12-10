"""Native Electronics Workbench 5.12 (.ewb) file codec.

Supports reading and writing all three EWB 5.x encryption modes reverse-engineered
directly from WEWB32.EXE:
  - EncryptionType 0: Uncompressed plaintext body directly after header.
  - EncryptionType 1: 32-byte block reverse + rolling 32-bit XOR cipher (A..P nibbles).
  - EncryptionType 2: 1024-byte chunks compressed with PKWARE DCL (implode/explode),
                      UU-style 5+3 bit ASCII encoding, '$' chunk delimiters, '!' EOF,
                      and 8-hex-char XOR-aggregated CRC-32 footer.
"""

from __future__ import annotations

import argparse
import dataclasses
import pathlib
import re
import struct
import sys
import zlib
from typing import Literal

EncryptionType = Literal[0, 1, 2]

# Key embedded in WEWB32.EXE at VA 0x005753bc (used by EncryptionType 1).
_KEY_TYPE1 = b"In the Big Inning, the Jays hit a homer\x00"
_KEY_TYPE1_MAX_IDX = 0x24  # wraps to 0 when index > 0x24 (0..36 inclusive)

# PKWARE DCL canonical Huffman bit-length tables (from Mark Adler's blast.c spec).
_LIT_LEN_PACKED = (
    11, 124, 8, 7, 28, 7, 188, 13, 76, 4, 10, 8, 12, 10, 12, 10, 8, 23, 8,
    9, 7, 6, 7, 8, 7, 6, 55, 8, 23, 24, 12, 11, 7, 9, 11, 12, 6, 7, 22, 5,
    7, 24, 6, 11, 9, 6, 7, 22, 7, 11, 38, 7, 9, 8, 25, 11, 8, 11, 9, 12,
    8, 12, 5, 38, 5, 38, 5, 11, 7, 5, 6, 21, 6, 10, 53, 8, 7, 24, 10, 27,
    44, 253, 253, 253, 252, 252, 252, 13, 12, 45, 12, 45, 12, 61, 12, 45,
    44, 173,
)
_LEN_LEN_PACKED = (2, 35, 36, 53, 38, 23)
_DIST_LEN_PACKED = (2, 20, 53, 230, 247, 151, 248)

_LEN_BASE = (3, 2, 4, 5, 6, 7, 8, 9, 10, 12, 16, 24, 40, 72, 136, 264)
_LEN_EXTRA = (0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8)

_CHUNK_SIZE = 1024  # 0x400 bytes per PKWARE DCL block in UUCompressedFile
_UU_WRAP_COL = 64   # emits '\n' after writing column index 64 (65 chars/line)


def _unpack_lengths(packed: tuple[int, ...]) -> list[int]:
    out: list[int] = []
    for byte in packed:
        out.extend([byte & 0x0F] * ((byte >> 4) + 1))
    return out


def _build_huffman(lengths: list[int]) -> tuple[list[int], list[int], list[tuple[int, int]]]:
    """Build canonical Huffman decode tables (counts, syms) and encode table.

    Encode table maps sym -> (lsb_first_bits, bit_len) already inverted for
    PKWARE DCL so bits can be written directly into an LSB-first bit buffer.
    """
    counts = [0] * 16
    for length in lengths:
        counts[length] += 1
    offs = [0] * 16
    for i in range(1, 15):
        offs[i + 1] = offs[i] + counts[i]
    syms = [0] * len(lengths)
    for sym, length in enumerate(lengths):
        if length:
            syms[offs[length]] = sym
            offs[length] += 1

    # Build exact inverse encode table directly from canonical codes.
    enc: list[tuple[int, int]] = [(0, 0)] * len(lengths)
    first = 0
    index = 0
    for length in range(1, 14):
        count = counts[length]
        for k in range(count):
            sym = syms[index + k]
            code = first + k
            # Decode reads bits MSB-first and XORs each bit with 1.
            # Pack bits into LSB-first integer for single-shot writing.
            lsb_bits = 0
            for bit_pos in range(length):
                msb_bit = (code >> (length - 1 - bit_pos)) & 1
                inv_bit = msb_bit ^ 1
                lsb_bits |= inv_bit << bit_pos
            enc[sym] = (lsb_bits, length)
        index += count
        first = (first + count) << 1
    return counts, syms, enc


_LIT_COUNTS, _LIT_SYMS, _LIT_ENC = _build_huffman(_unpack_lengths(_LIT_LEN_PACKED))
_LEN_COUNTS, _LEN_SYMS, _LEN_ENC = _build_huffman(_unpack_lengths(_LEN_LEN_PACKED))
_DIST_COUNTS, _DIST_SYMS, _DIST_ENC = _build_huffman(_unpack_lengths(_DIST_LEN_PACKED))

# Precompute length -> (len_sym, extra_val, extra_bits) for lengths 2..518
_LEN_LOOKUP: dict[int, tuple[int, int, int]] = {}
for _sym, (_base, _extra) in enumerate(zip(_LEN_BASE, _LEN_EXTRA)):
    _max_off = (1 << _extra) - 1
    for _off in range(_max_off + 1):
        _val = _base + _off
        if _val <= 518:  # 519 is EOF marker
            _LEN_LOOKUP[_val] = (_sym, _off, _extra)


class EWBCodecError(ValueError):
    """Raised when an .ewb file cannot be decoded or encoded."""


@dataclasses.dataclass
class EWBHeader:
    """Plaintext header metadata present at the top of every EWB 5.x file."""

    version: int = 5
    charset: str = "ANSI"
    description: str = ""
    encryption_type: EncryptionType = 2
    using_vector_graphics: int = 0

    def format_bytes(self) -> bytes:
        desc_lines = self.description.splitlines() if self.description else [""]
        formatted_desc = "\r\n".join(
            f'"{line.replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}" '
            for line in desc_lines
        )
        header = (
            f"Electronics Workbench Circuit File\r\n"
            f"Version: {self.version}\r\n"
            f"Charset: {self.charset}\r\n"
            f"Description: \r\n"
            f"{formatted_desc}\r\n"
            f"\r\n"
            f"EncryptionType: {self.encryption_type}\r\n"
            f"UsingVectorGraphics: {self.using_vector_graphics}\r\n"
        )
        return header.encode("latin1")


@dataclasses.dataclass
class EWBFile:
    """Decoded Electronics Workbench 5.x circuit file."""

    header: EWBHeader
    body: str
    crc_valid: bool | None = None
    file_crc: int | None = None
    computed_crc: int | None = None


def explode_pkware_dcl(data: bytes) -> bytes:
    """Decompress a single PKWARE Data Compression Library (DCL) stream."""
    if len(data) < 2:
        raise EWBCodecError("PKWARE DCL stream too short")
    lit_mode = data[0]
    dict_bits = data[1]
    if lit_mode not in (0, 1) or dict_bits not in (4, 5, 6):
        raise EWBCodecError(
            f"Invalid PKWARE DCL header: lit_mode={lit_mode}, dict_bits={dict_bits}"
        )

    pos = 2
    bitbuf = 0
    bitcnt = 0
    n = len(data)

    def read_bits(need: int) -> int:
        nonlocal pos, bitbuf, bitcnt
        while bitcnt < need:
            if pos >= n:
                raise EWBCodecError("Unexpected EOF inside PKWARE DCL stream")
            bitbuf |= data[pos] << bitcnt
            pos += 1
            bitcnt += 8
        val = bitbuf & ((1 << need) - 1)
        bitbuf >>= need
        bitcnt -= need
        return val

    def decode_sym(counts: list[int], syms: list[int]) -> int:
        code = 0
        first = 0
        index = 0
        for length in range(1, 14):
            code |= read_bits(1) ^ 1
            count = counts[length]
            if code - count < first:
                return syms[index + (code - first)]
            index += count
            first = (first + count) << 1
            code <<= 1
        raise EWBCodecError("Invalid Huffman code in PKWARE DCL stream")

    out = bytearray()
    while True:
        if read_bits(1):
            sym = decode_sym(_LEN_COUNTS, _LEN_SYMS)
            length = _LEN_BASE[sym] + read_bits(_LEN_EXTRA[sym])
            if length == 519:
                break
            extra_dist = 2 if length == 2 else dict_bits
            dist = (decode_sym(_DIST_COUNTS, _DIST_SYMS) << extra_dist) + read_bits(extra_dist) + 1
            if dist > len(out):
                raise EWBCodecError(f"Back-reference distance {dist} exceeds output size {len(out)}")
            for _ in range(length):
                out.append(out[-dist])
        else:
            b = decode_sym(_LIT_COUNTS, _LIT_SYMS) if lit_mode else read_bits(8)
            out.append(b)
    return bytes(out)


def implode_pkware_dcl(data: bytes, dict_bits: int = 4, compress: bool = True) -> bytes:
    """Compress a byte chunk into PKWARE DCL binary format (CMP_BINARY, 1KB window).

    Uses greedy LZ77 matching within the 1024-byte window (or literal-only if
    compress=False), guaranteeing exact compatibility with WEWB32.EXE's explode().
    """
    if dict_bits not in (4, 5, 6):
        raise EWBCodecError(f"Unsupported dict_bits={dict_bits}; expected 4, 5, or 6")

    out = bytearray([0, dict_bits])  # CMP_BINARY (0), dict_bits (4 = 1024)
    bitbuf = 0
    bitcnt = 0

    def write_bits(val: int, count: int) -> None:
        nonlocal bitbuf, bitcnt
        bitbuf |= (val & ((1 << count) - 1)) << bitcnt
        bitcnt += count
        while bitcnt >= 8:
            out.append(bitbuf & 0xFF)
            bitbuf >>= 8
            bitcnt -= 8

    n = len(data)
    max_dist_long = 1 << (dict_bits + 6)  # 64 * 16 = 1024 for dict_bits=4
    max_dist_len2 = 1 << (2 + 6)          # 64 * 4 = 256 for length == 2
    max_match = 518

    if not compress:
        for b in data:
            write_bits(0, 1)
            write_bits(b, 8)
    else:
        # Hash 2-byte prefixes to positions for fast greedy LZ77 on 1KB blocks.
        heads: dict[bytes, list[int]] = {}
        i = 0
        while i < n:
            best_len = 0
            best_dist = 0
            if i + 2 <= n:
                key = data[i : i + 2]
                candidates = heads.get(key)
                if candidates:
                    # Check most recent positions first (smaller distance -> shorter Huffman code).
                    for prev in reversed(candidates):
                        dist = i - prev
                        if dist > max_dist_long:
                            break
                        limit = min(max_match, n - i)
                        mlen = 2
                        while mlen < limit and data[prev + mlen] == data[i + mlen]:
                            mlen += 1
                        if mlen == 2 and dist > max_dist_len2:
                            continue
                        # Only accept length 2 if encoding is actually shorter than 2 literals (18 bits).
                        if mlen == 2:
                            dist_code_bits = _DIST_ENC[(dist - 1) >> 2][1]
                            if 1 + _LEN_ENC[1][1] + dist_code_bits + 2 >= 18:
                                continue
                        if mlen > best_len:
                            best_len = mlen
                            best_dist = dist
                            if best_len == limit:
                                break
                heads.setdefault(key, []).append(i)

            if best_len >= 2:
                # Register skipped intermediate 2-byte prefixes for better subsequent matches.
                for step in range(1, best_len):
                    if i + step + 2 <= n:
                        heads.setdefault(data[i + step : i + step + 2], []).append(i + step)
                sym, extra_val, extra_bits = _LEN_LOOKUP[best_len]
                write_bits(1, 1)
                len_bits, len_nbits = _LEN_ENC[sym]
                write_bits(len_bits, len_nbits)
                if extra_bits:
                    write_bits(extra_val, extra_bits)
                ed = 2 if best_len == 2 else dict_bits
                d = best_dist - 1
                dist_bits_val, dist_nbits = _DIST_ENC[d >> ed]
                write_bits(dist_bits_val, dist_nbits)
                write_bits(d & ((1 << ed) - 1), ed)
                i += best_len
            else:
                write_bits(0, 1)
                write_bits(data[i], 8)
                i += 1

    # Write EOF marker: flag 1 + len_sym 15 (base 264) + extra 255 -> 519.
    write_bits(1, 1)
    eof_bits, eof_nbits = _LEN_ENC[15]
    write_bits(eof_bits, eof_nbits)
    write_bits(255, 8)
    if bitcnt > 0:
        out.append(bitbuf & 0xFF)
    return bytes(out)


def _parse_header_and_body_offset(raw: bytes) -> tuple[EWBHeader, int]:
    """Parse the plaintext .ewb header and return (header, body_start_offset)."""
    if not raw.startswith(b"Electronics Workbench Circuit File"):
        raise EWBCodecError("Missing 'Electronics Workbench Circuit File' signature")

    # Find UsingVectorGraphics line (or EncryptionType line if older).
    uvg_match = re.search(rb"UsingVectorGraphics:\s*(\d+)\s*\r?\n", raw)
    enc_match = re.search(rb"EncryptionType:\s*(\d+)\s*\r?\n", raw)
    if not enc_match:
        raise EWBCodecError("Missing 'EncryptionType:' field in header")

    etype = int(enc_match.group(1))
    if etype not in (0, 1, 2):
        raise EWBCodecError(f"Unsupported EncryptionType: {etype}")

    header_end = uvg_match.end() if uvg_match else enc_match.end()
    header_text = raw[:header_end].decode("latin1")

    ver_m = re.search(r"Version:\s*(\d+)", header_text)
    charset_m = re.search(r"Charset:\s*(\S+)", header_text)
    uvg_val = int(uvg_match.group(1)) if uvg_match else 0

    # Extract Description quoted string(s) between "Description:" and "EncryptionType:".
    desc_m = re.search(r"Description:\s*\r?\n(.*?)\r?\n\s*\r?\nEncryptionType:", header_text, re.S)
    desc_lines: list[str] = []
    if desc_m:
        for line in desc_m.group(1).splitlines():
            s = line.strip()
            if s.startswith('"') and s.endswith('"'):
                s = s[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            desc_lines.append(s)
    description = "\n".join(desc_lines)

    header = EWBHeader(
        version=int(ver_m.group(1)) if ver_m else 5,
        charset=charset_m.group(1) if charset_m else "ANSI",
        description=description,
        encryption_type=etype,  # type: ignore[arg-type]
        using_vector_graphics=uvg_val,
    )

    body_start = header_end
    if etype in (1, 2):
        if body_start >= len(raw) or raw[body_start : body_start + 1] != b"/":
            # Tolerate optional blank line before '/'
            slash_pos = raw.find(b"/", header_end)
            if slash_pos == -1 or slash_pos - header_end > 8:
                raise EWBCodecError(f"Expected '/' marker before encrypted body (EncryptionType {etype})")
            body_start = slash_pos + 1
        else:
            body_start += 1

    return header, body_start


def _xor_type1_block(buf: bytearray, total_file_size: int) -> None:
    """In-place EncryptionType 1 rolling 32-bit XOR transform (WEWB32.EXE 0x4669e2)."""
    n = len(buf)
    off = 0
    key_idx = 0
    while n - off >= 4:
        word = struct.unpack_from("<I", buf, off)[0]
        key_word = struct.unpack_from("<I", _KEY_TYPE1, key_idx)[0]
        struct.pack_into("<I", buf, off, (word ^ total_file_size ^ key_word) & 0xFFFFFFFF)
        key_idx = 0 if key_idx >= _KEY_TYPE1_MAX_IDX else key_idx + 1
        off += 4


def _decode_type1(raw: bytes, body_start: int) -> bytes:
    total_size = len(raw)
    body = raw[body_start:]
    out = bytearray()
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if len(line) % 2 != 0:
            raise EWBCodecError("Odd character count in EncryptionType 1 line")
        buf = bytearray(
            (((line[j] - 65) & 0x0F) << 4) | ((line[j + 1] - 65) & 0x0F)
            for j in range(0, len(line), 2)
        )
        _xor_type1_block(buf, total_size)
        buf.reverse()
        out.extend(buf)
    return bytes(out)


def _encode_type1(header_bytes: bytes, plaintext: bytes) -> bytes:
    """Encode plaintext with EncryptionType 1 matching WEWB32.EXE 0x468730."""
    prefix = header_bytes + b"/"
    n = len(plaintext)
    rem = n % 32
    full_lines = n // 32
    # Compute final encrypted file size (needed as XOR salt per WEWB32.EXE 0x46875b).
    total_size = len(prefix) + full_lines * 66 + ((rem * 2 + 2) if rem else 0)

    chunks: list[bytes] = []
    pos = 0
    if rem:
        chunks.append(plaintext[:rem])
        pos = rem
    while pos < n:
        chunks.append(plaintext[pos : pos + 32])
        pos += 32

    out = bytearray(prefix)
    for chunk in chunks:
        buf = bytearray(chunk)
        buf.reverse()
        _xor_type1_block(buf, total_size)
        for b in buf:
            out.append(((b >> 4) & 0x0F) + 65)
            out.append((b & 0x0F) + 65)
        out.extend(b"\r\n")
    assert len(out) == total_size
    return bytes(out)


def _decode_type2(raw: bytes, body_start: int) -> tuple[bytes, int, int]:
    body_text = raw[body_start:].decode("latin1")
    bang = body_text.rfind("!")
    if bang == -1:
        raise EWBCodecError("Missing '!' end-of-stream marker in EncryptionType 2 body")

    # Line wrapping may split the 8-hex-digit CRC across a newline (e.g. '!5fa\ne9d2b').
    crc_hex = "".join(ch for ch in body_text[bang + 1 :] if ch not in "\r\n \t")
    if len(crc_hex) < 8:
        raise EWBCodecError(f"Truncated CRC footer in EncryptionType 2 body: {crc_hex!r}")
    file_crc = int(crc_hex[:8], 16)

    stream = "".join(ch for ch in body_text[:bang] if ch not in "\r\n")
    chunks = [chunk for chunk in stream.split("$") if chunk]

    out = bytearray()
    computed_crc = 0
    for idx, chunk in enumerate(chunks):
        if len(chunk) % 2 != 0:
            raise EWBCodecError(f"Odd character count in EncryptionType 2 chunk {idx}")
        compressed = bytes(
            (((ord(chunk[j]) - 0x30) << 3) + ((ord(chunk[j + 1]) - 0x30) >> 2)) & 0xFF
            for j in range(0, len(chunk), 2)
        )
        decompressed = explode_pkware_dcl(compressed)
        out.extend(decompressed)
        computed_crc ^= zlib.crc32(decompressed) & 0xFFFFFFFF

    return bytes(out), file_crc, computed_crc


def _encode_type2(header_bytes: bytes, plaintext: bytes, compress: bool = True) -> bytes:
    """Encode plaintext with EncryptionType 2 matching WEWB32.EXE UUCompressedFile."""
    out = bytearray(header_bytes)
    out.append(ord("/"))
    col = 0

    def emit_char(ch: int) -> None:
        nonlocal col
        out.append(ch)
        if col == _UU_WRAP_COL:
            out.append(0x0A)
            col = 0
        else:
            col += 1

    xor_crc = 0
    if not plaintext:
        # Still emit a valid empty chunk if plaintext is empty.
        chunks = [b""]
    else:
        chunks = [plaintext[i : i + _CHUNK_SIZE] for i in range(0, len(plaintext), _CHUNK_SIZE)]

    for chunk in chunks:
        xor_crc ^= zlib.crc32(chunk) & 0xFFFFFFFF
        comp = implode_pkware_dcl(chunk, dict_bits=4, compress=compress)
        for b in comp:
            emit_char((b >> 3) + 0x30)
            emit_char(((b & 7) << 2) + 0x30)
        emit_char(ord("$"))

    emit_char(ord("!"))
    for ch in f"{xor_crc:08x}".encode("ascii"):
        emit_char(ch)
    return bytes(out)


def decode_ewb_bytes(raw: bytes, verify_crc: bool = True) -> EWBFile:
    """Decode raw bytes of an .ewb file into an EWBFile object."""
    header, body_start = _parse_header_and_body_offset(raw)
    if header.encryption_type == 0:
        body_bytes = raw[body_start:]
        return EWBFile(header=header, body=body_bytes.decode("latin1"), crc_valid=None)
    if header.encryption_type == 1:
        body_bytes = _decode_type1(raw, body_start)
        return EWBFile(header=header, body=body_bytes.decode("latin1"), crc_valid=None)
    if header.encryption_type == 2:
        body_bytes, file_crc, computed_crc = _decode_type2(raw, body_start)
        crc_ok = file_crc == computed_crc
        if verify_crc and not crc_ok:
            raise EWBCodecError(
                f"CRC mismatch: file has {file_crc:08x}, computed {computed_crc:08x}"
            )
        return EWBFile(
            header=header,
            body=body_bytes.decode("latin1"),
            crc_valid=crc_ok,
            file_crc=file_crc,
            computed_crc=computed_crc,
        )
    raise EWBCodecError(f"Unsupported EncryptionType: {header.encryption_type}")


def decode_ewb_file(path: str | pathlib.Path, verify_crc: bool = True) -> EWBFile:
    """Read and decode an .ewb file from disk."""
    return decode_ewb_bytes(pathlib.Path(path).read_bytes(), verify_crc=verify_crc)


def encode_ewb_bytes(
    body: str | bytes,
    header: EWBHeader | None = None,
    encryption_type: EncryptionType | None = None,
    compress: bool = True,
) -> bytes:
    """Encode circuit body text and header into a valid EWB 5.x file."""
    hdr = dataclasses.replace(header) if header is not None else EWBHeader()
    if encryption_type is not None:
        hdr.encryption_type = encryption_type

    plaintext = body.encode("latin1") if isinstance(body, str) else body
    header_bytes = hdr.format_bytes()

    if hdr.encryption_type == 0:
        return header_bytes + plaintext
    if hdr.encryption_type == 1:
        return _encode_type1(header_bytes, plaintext)
    if hdr.encryption_type == 2:
        return _encode_type2(header_bytes, plaintext, compress=compress)
    raise EWBCodecError(f"Unsupported EncryptionType: {hdr.encryption_type}")


def encode_ewb_file(
    path: str | pathlib.Path,
    body: str | bytes,
    header: EWBHeader | None = None,
    encryption_type: EncryptionType | None = None,
    compress: bool = True,
) -> pathlib.Path:
    """Encode and write an .ewb file to disk."""
    out_path = pathlib.Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(
        encode_ewb_bytes(body=body, header=header, encryption_type=encryption_type, compress=compress)
    )
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ewb-codec",
        description="Decode, encode, and inspect Electronics Workbench 5.12 (.ewb) files.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_dec = sub.add_parser("decode", help="Decode an .ewb file to plaintext")
    p_dec.add_argument("input", type=pathlib.Path, help="Input .ewb file")
    p_dec.add_argument("-o", "--output", type=pathlib.Path, help="Output file (default: stdout)")
    p_dec.add_argument("--no-crc", action="store_true", help="Skip CRC verification")

    p_enc = sub.add_parser("encode", help="Encode plaintext body into an .ewb file")
    p_enc.add_argument("input", type=pathlib.Path, help="Input plaintext body file")
    p_enc.add_argument("-o", "--output", type=pathlib.Path, required=True, help="Output .ewb file")
    p_enc.add_argument(
        "-t",
        "--type",
        dest="encryption_type",
        type=int,
        choices=(0, 1, 2),
        default=2,
        help="EncryptionType (0=plain, 1=XOR, 2=PKWARE DCL, default: 2)",
    )
    p_enc.add_argument("--description", default="", help="Circuit description header")

    p_ins = sub.add_parser("inspect", help="Show header, encryption, CRC, and summary of .ewb file")
    p_ins.add_argument("input", type=pathlib.Path, help="Input .ewb file")

    args = parser.parse_args(argv)

    if args.cmd == "decode":
        ewb = decode_ewb_file(args.input, verify_crc=not args.no_crc)
        if args.output:
            args.output.write_bytes(ewb.body.encode("latin1"))
        else:
            sys.stdout.write(ewb.body)
        return 0

    if args.cmd == "encode":
        body_bytes = args.input.read_bytes()
        hdr = EWBHeader(description=args.description, encryption_type=args.encryption_type)
        encode_ewb_file(args.output, body_bytes, header=hdr)
        print(f"Wrote {args.output} ({args.output.stat().st_size} bytes, EncryptionType={args.encryption_type})")
        return 0

    if args.cmd == "inspect":
        ewb = decode_ewb_file(args.input, verify_crc=False)
        print(f"File:                {args.input}")
        print(f"Version:             {ewb.header.version}")
        print(f"Charset:             {ewb.header.charset}")
        print(f"EncryptionType:      {ewb.header.encryption_type}")
        print(f"UsingVectorGraphics: {ewb.header.using_vector_graphics}")
        if ewb.header.description:
            print(f"Description:         {ewb.header.description!r}")
        if ewb.file_crc is not None:
            print(
                f"CRC-32 (XOR):        file={ewb.file_crc:08x} computed={ewb.computed_crc:08x} "
                f"valid={ewb.crc_valid}"
            )
        lines = ewb.body.splitlines()
        root = lines[0].strip() if lines else ""
        comps = sum(1 for l in lines if l.strip() == "Comp")
        insts = sum(1 for l in lines if l.strip() == "Instrument")
        wires = sum(1 for l in lines if l.strip() == "Wire")
        print(f"Plaintext size:      {len(ewb.body)} bytes ({len(lines)} lines)")
        print(f"Root node:           {root}")
        print(f"Elements summary:    {comps} components, {insts} instruments, {wires} wires")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
