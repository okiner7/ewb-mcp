"""Tests for EWB 5.12 native .ewb codec (EncryptionType 0, 1, 2)."""

from __future__ import annotations

import pathlib

import pytest

from ewb_mcp.codec import (
    EWBCodecError,
    EWBHeader,
    decode_ewb_bytes,
    decode_ewb_file,
    encode_ewb_bytes,
    explode_pkware_dcl,
    implode_pkware_dcl,
)

EWB512_DIR = pathlib.Path("/home/vinio666/Projects/EWB512")


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"A",
        b"Hello Electronics Workbench!",
        b"Project_5_1 \r\n{\r\n" + b"  Comp { Label R \"R1\" Value r 1000 }\r\n" * 25 + b"}\r\n",
        bytes(range(256)) * 4,
    ],
)
def test_pkware_dcl_roundtrip(payload: bytes) -> None:
    compressed = implode_pkware_dcl(payload, dict_bits=4, compress=True)
    decompressed = explode_pkware_dcl(compressed)
    assert decompressed == payload

    uncompressed = implode_pkware_dcl(payload, dict_bits=4, compress=False)
    assert explode_pkware_dcl(uncompressed) == payload


@pytest.mark.parametrize("enc_type", [0, 1, 2])
def test_encode_decode_roundtrip_all_types(enc_type: int) -> None:
    body = (
        'Project_5_1 \r\n{ \r\n  CircuitHeader \r\n  { \r\n'
        '    InternalCircuitVersion i 511 \r\n  }\r\n'
        '  Circuit { Elements { ' + 'Comp { Id i 1 } ' * 120 + '} }\r\n}\r\n'
    )
    hdr = EWBHeader(
        version=5,
        charset="ANSI",
        description="Test round-trip circuit\nSecond line",
        encryption_type=enc_type,  # type: ignore[arg-type]
        using_vector_graphics=0,
    )
    raw = encode_ewb_bytes(body, header=hdr)
    decoded = decode_ewb_bytes(raw, verify_crc=True)
    assert decoded.header.encryption_type == enc_type
    assert decoded.header.version == 5
    assert decoded.header.description == hdr.description
    assert decoded.body == body
    if enc_type == 2:
        assert decoded.crc_valid is True


def test_type2_crc_tamper_detection() -> None:
    raw = encode_ewb_bytes("Project_5_1 \r\n{\r\n}\r\n", encryption_type=2)
    bang = raw.rfind(b"!")
    # Flip last hex digit
    last = raw[-1:]
    flipped = b"0" if last != b"0" else b"1"
    tampered = raw[:-1] + flipped
    assert bang != -1
    with pytest.raises(EWBCodecError, match="CRC mismatch"):
        decode_ewb_bytes(tampered, verify_crc=True)


@pytest.mark.skipif(not EWB512_DIR.exists(), reason="EWB512 sample directory not present")
def test_decode_all_ewb512_samples() -> None:
    ewb_files = sorted(
        list(EWB512_DIR.rglob("*.ewb")) + list(EWB512_DIR.rglob("*.EWB"))
    )
    assert len(ewb_files) >= 50
    enc_types_seen: set[int] = set()
    for path in ewb_files:
        ewb = decode_ewb_file(path, verify_crc=True)
        enc_types_seen.add(ewb.header.encryption_type)
        assert ewb.body.lstrip().startswith("Project"), f"Unexpected body in {path}"
        if ewb.header.encryption_type == 2:
            assert ewb.crc_valid is True, f"CRC mismatch in {path}"
    assert 1 in enc_types_seen
    assert 2 in enc_types_seen


@pytest.mark.skipif(not (EWB512_DIR / "toe1.ewb").exists(), reason="toe1.ewb not present")
def test_reencode_toe1_all_modes() -> None:
    orig = decode_ewb_file(EWB512_DIR / "toe1.ewb", verify_crc=True)
    for etype in (0, 1, 2):
        reencoded = encode_ewb_bytes(orig.body, header=orig.header, encryption_type=etype)
        reparsed = decode_ewb_bytes(reencoded, verify_crc=True)
        assert reparsed.body == orig.body
        if etype == 2:
            assert reparsed.crc_valid is True
            # Verify actual compression ratio is reasonable (comparable to original ~14KB)
            assert len(reencoded) < len(orig.body) * 0.9
