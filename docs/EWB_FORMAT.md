# Electronics Workbench 5.12 (`.ewb`) File Format

Reverse-engineered directly from `WEWB32.EXE` (EWB 5.12, 1998, Borland C++ PE32).

## 1. Plaintext Header

Every `.ewb` version 5 file begins with an ASCII/Latin-1 CRLF header:

```text
Electronics Workbench Circuit File
Version: 5
Charset: ANSI
Description: 
"" 

EncryptionType: 2
UsingVectorGraphics: 0
```

- When `EncryptionType` is `1` or `2`, a single `/` byte (`0x2F`) immediately precedes the encoded body (`WEWB32.EXE` `0x00468581`).
- When `EncryptionType` is `0`, there is **no** `/` byte; the plaintext circuit tree (`Project` / `Project_5_1`) begins directly after `UsingVectorGraphics: 0\r\n`.

## 2. Body Encoding Modes

### `EncryptionType: 0` (Plaintext)
Uncompressed, unencrypted brace-delimited tree text. Accepted natively by `WEWB32.EXE` (`0x00467915`).

### `EncryptionType: 1` (Reverse + Rolling XOR)
Implemented in `WEWB32.EXE` at `0x00468730` (writer) and `0x004669e2` / `0x00466a1b` / `0x00466a63`:
1. Plaintext is split into lines of up to 32 bytes (leading remainder chunk first, then 32-byte blocks).
2. Each block is byte-reversed in place (`0x00466a1b`).
3. Each full little-endian `uint32` word in the block is XORed with `total_encrypted_file_size` and with a 4-byte sliding window into the key at VA `0x005753bc`:
   ```text
   "In the Big Inning, the Jays hit a homer\0"
   ```
   (key byte offset increments by 1 per 32-bit word, wrapping back to `0` after `0x24`).
4. Each byte is encoded as two uppercase letters `((b >> 4) + 'A')` and `((b & 0xF) + 'A')`, terminated with `\r\n`.

### `EncryptionType: 2` (`UUCompressedFile` — PKWARE DCL + ASCII + XOR-CRC32)
Implemented in `WEWB32.EXE` at `0x004a9a85`..`0x004aa0a4`:
1. Plaintext is split into chunks of up to `1024` bytes (`0x400`).
2. Each chunk is compressed independently with **PKWARE Data Compression Library (`implode`)** (`CMP_BINARY = 0`, `dict_bits = 4` / 1024-byte window, header bytes `0x00 0x04`).
3. Each compressed byte `b` is encoded into 2 printable ASCII chars (`0x004a9bd8`):
   - `c1 = (b >> 3) + 0x30`
   - `c2 = ((b & 7) << 2) + 0x30`
   - Decode (`0x004a9b3e`): `b = (((c1 - 0x30) << 3) + ((c2 - 0x30) >> 2)) & 0xFF`
4. Each chunk ends with `$` (`0x24`).
5. The final chunk is followed by `!` (`0x21`) and an 8-character lowercase hex checksum (`%08x`): the bitwise **XOR** of standard IEEE CRC-32 (`zlib.crc32`) over each uncompressed 1024-byte chunk.
6. All output characters after `/` (including `$`, `!`, and the 8 hex CRC digits) pass through a line wrapper (`0x004a9a85`) that inserts `\n` after every 65th character (so the 8-char CRC itself can be split across a newline).

## 3. Decoded Circuit Tree Structure

The decoded body is a human-readable indented tree:
- Root: `Project_5_1` (EWB 5.12) or `Project` (earlier 5.0/5.1)
- Typed leaf fields:
  - `i <int>` / `i:<count> <int> ...`
  - `r <float>` / `r:<count> <float> ...`
  - `R "<string>"`
- Main sections:
  - `CircuitHeader` (`InternalCircuitVersion`, `ZoomFactor`, `VersionSpecific`, `Library`, `PrintSettings`)
  - `Circuit`
    - `Models` (embedded custom SPICE parameter models)
    - `Preferences` (grid, fonts, wiring rules)
    - `Elements` (`Comp` and `Instrument` entries with coordinates, pins, values, labels)
    - `Wires` (`Wire` / `Nodes` connectivity and routing points)
