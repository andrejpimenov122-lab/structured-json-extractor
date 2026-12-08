"""In-project unit tests for json_extractor_ext.jcs_canonicalizer (RFC 8785 JCS)."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import json_extractor_ext.jcs_canonicalizer as jcs_module  # noqa: E402
from json_extractor_ext.jcs_canonicalizer import (  # noqa: E402
    _float_text,
    _quote,
    canonicalize_json,
    content_sha256,
)


def test_public_api_exports() -> None:
    assert jcs_module.__all__ == ["canonicalize_json", "content_sha256"]


def test_primitives_null_and_booleans() -> None:
    assert canonicalize_json(None) == "null"
    assert canonicalize_json(True) == "true"
    assert canonicalize_json(False) == "false"
    # bool subclasses int in Python; verify booleans never serialize as 1/0
    assert canonicalize_json([True, False, 1, 0]) == "[true,false,1,0]"


def test_utf16_code_unit_key_sorting_rfc8785_vector() -> None:
    # RFC 8785 Section 3.2.3 key ordering by UTF-16 code units:
    # U+1F600 encodes in UTF-16BE as D83D DE00, so 0xD83D sorts BEFORE
    # BMP code points U+E000 (0xE000) and U+FB33 (0xFB33), even though
    # 0x1F600 > 0xFB33 > 0xE000 by Unicode scalar value.
    payload = {
        "\ufb33": "hebrew",
        "\ue000": "private-use",
        "\U0001f600": "grinning",
        "\u20ac": "euro",
        "\u00f6": "o-umlaut",
        "\u0080": "c1-control",
        "10": "ten",
        "1": "one",
        "\r": "cr",
    }
    expected = (
        '{"\\r":"cr",'
        '"1":"one",'
        '"10":"ten",'
        '"\u0080":"c1-control",'
        '"\u00f6":"o-umlaut",'
        '"\u20ac":"euro",'
        '"\U0001f600":"grinning",'
        '"\ue000":"private-use",'
        '"\ufb33":"hebrew"}'
    )
    assert canonicalize_json(payload) == expected


def test_no_whitespace_in_containers() -> None:
    assert canonicalize_json({}) == "{}"
    assert canonicalize_json([]) == "[]"
    nested = {"b": [1, {"d": 4, "c": 3}], "a": []}
    assert canonicalize_json(nested) == '{"a":[],"b":[1,{"c":3,"d":4}]}'
    # Whitespace inside string literals is preserved verbatim
    with_spaces = {"key name": "value with  spaces"}
    assert canonicalize_json(with_spaces) == '{"key name":"value with  spaces"}'


def test_string_escaping_quotes_backslash_and_short_controls() -> None:
    raw = 'quote:" slash:\\ solidus:/ bs:\b ff:\f nl:\n cr:\r tab:\t'
    expected = '"quote:\\" slash:\\\\ solidus:/ bs:\\b ff:\\f nl:\\n cr:\\r tab:\\t"'
    assert canonicalize_json(raw) == expected


def test_string_escaping_c0_control_characters() -> None:
    raw = "\x00\x01\x07\x0b\x1b\x1f"
    expected = '"\\u0000\\u0001\\u0007\\u000b\\u001b\\u001f"'
    assert canonicalize_json(raw) == expected


def test_non_ascii_strings_preserved_unescaped_and_normalization_kept() -> None:
    # Module uses json.dumps(..., ensure_ascii=False), keeping UTF-8 characters unescaped
    sample = "café € 日本語 🌍"
    encoded = canonicalize_json(sample)
    assert encoded == '"café € 日本語 🌍"'
    assert "\\u" not in encoded

    # NFC vs NFD sequences are preserved without Unicode normalization
    nfc = "\u00e9"
    nfd = "e\u0301"
    assert canonicalize_json(nfc) == '"\u00e9"'
    assert canonicalize_json(nfd) == '"e\u0301"'
    assert canonicalize_json(nfc) != canonicalize_json(nfd)


def test_surrogate_code_points_rejected_in_values_and_keys() -> None:
    for surrogate in ("\ud800", "\udbff", "\udc00", "\udfff"):
        with pytest.raises(ValueError, match="surrogate"):
            canonicalize_json(f"prefix-{surrogate}-suffix")
        with pytest.raises(ValueError, match="surrogate"):
            canonicalize_json({f"key-{surrogate}": 1})


def test_integers_vs_floats_and_large_integers() -> None:
    assert canonicalize_json(0) == "0"
    assert canonicalize_json(1) == "1"
    assert canonicalize_json(1.0) == "1"
    assert canonicalize_json(-1) == "-1"
    assert canonicalize_json(-1.0) == "-1"
    assert canonicalize_json(1) == canonicalize_json(1.0)

    # Python integers retain exact precision beyond IEEE-754 double precision
    huge = 10**30 + 7
    neg_huge = -(2**100) - 3
    assert canonicalize_json(huge) == str(huge)
    assert canonicalize_json(neg_huge) == str(neg_huge)


def test_negative_zero_and_positive_zero() -> None:
    assert canonicalize_json(0.0) == "0"
    assert canonicalize_json(-0.0) == "0"
    assert canonicalize_json([-0.0, 0.0, 0]) == "[0,0,0]"


def test_float_decimal_range_and_common_fractions() -> None:
    assert canonicalize_json(0.1) == "0.1"
    assert canonicalize_json(-0.25) == "-0.25"
    assert canonicalize_json(12.50) == "12.5"
    assert canonicalize_json(0.0005) == "0.0005"
    # Lower boundary of ECMAScript fixed decimal notation: 1e-6 -> 0.000001
    assert canonicalize_json(1e-6) == "0.000001"
    assert canonicalize_json(-1e-6) == "-0.000001"
    # Upper integer-like float just below 1e21 uses decimal digits without exponent
    assert canonicalize_json(1e20) == "100000000000000000000"


def test_float_scientific_notation_boundaries() -> None:
    # abs(value) >= 1e21 uses exponential notation with explicit '+' sign
    assert canonicalize_json(1e21) == "1e+21"
    assert canonicalize_json(-1e21) == "-1e+21"
    assert canonicalize_json(1.5e22) == "1.5e+22"
    # abs(value) < 1e-6 uses exponential notation with '-' sign
    assert canonicalize_json(1e-7) == "1e-7"
    assert canonicalize_json(-1.25e-7) == "-1.25e-7"


def test_nan_and_infinity_rejected() -> None:
    for non_finite in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="NaN and infinity"):
            canonicalize_json(non_finite)
        with pytest.raises(ValueError, match="NaN and infinity"):
            canonicalize_json({"nested": [1, non_finite]})
        with pytest.raises(ValueError, match="NaN and infinity"):
            content_sha256([non_finite])


def test_nested_arrays_and_objects_preserve_array_order_and_immutability() -> None:
    original = {
        "z": [{"b": 2, "a": 1}, {"d": [3, 1, 2], "c": None}],
        "a": [True, False, "text", 1.0, -0.0],
    }
    snapshot = copy.deepcopy(original)

    result = canonicalize_json(original)
    assert result == (
        '{"a":[true,false,"text",1,0],'
        '"z":[{"a":1,"b":2},{"c":null,"d":[3,1,2]}]}'
    )
    assert original == snapshot
    assert list(original.keys()) == ["z", "a"]


def test_acyclic_shared_container_references_allowed() -> None:
    shared_leaf = {"y": 2, "x": 1}
    shared_list = [shared_leaf, shared_leaf]
    root = {"second": shared_list, "first": shared_list}

    assert canonicalize_json(root) == (
        '{"first":[{"x":1,"y":2},{"x":1,"y":2}],'
        '"second":[{"x":1,"y":2},{"x":1,"y":2}]}'
    )


def test_circular_references_rejected() -> None:
    cyclic_list: list[object] = []
    cyclic_list.append(cyclic_list)
    with pytest.raises(ValueError, match="Circular reference"):
        canonicalize_json(cyclic_list)

    cyclic_dict: dict[str, object] = {}
    cyclic_dict["self"] = cyclic_dict
    with pytest.raises(ValueError, match="Circular reference"):
        canonicalize_json(cyclic_dict)

    mutual_a: dict[str, object] = {}
    mutual_b: list[object] = [mutual_a]
    mutual_a["child"] = mutual_b
    with pytest.raises(ValueError, match="Circular reference"):
        canonicalize_json(mutual_a)


def test_unsupported_types_and_non_string_keys_rejected() -> None:
    for bad_value in ((1, 2), {1, 2}, b"bytes", object()):
        with pytest.raises(TypeError, match="Unsupported JSON type"):
            canonicalize_json(bad_value)

    for bad_key_dict in ({1: "int"}, {None: "none"}, {True: "bool"}):
        with pytest.raises(TypeError, match="JSON object keys must be strings"):
            canonicalize_json(bad_key_dict)


def test_idempotence_round_trip() -> None:
    samples: list[object] = [
        None,
        True,
        False,
        0,
        -0.0,
        1.0,
        0.1,
        1e-6,
        1e-7,
        1e20,
        1e21,
        -1.25e-7,
        'line1\n"quoted"\\slash\x00café🌍',
        {
            "\ue000": [1.0, -0.0, 0.1, 1e21, 1e-7],
            "\U0001f600": {"z": True, "a": None, "m": "ok"},
            "nested": [{"k2": "v2", "k1": "v1"}, []],
        },
    ]
    for sample in samples:
        canonical = canonicalize_json(sample)
        reparsed = json.loads(canonical)
        assert canonicalize_json(reparsed) == canonical


def test_content_sha256_format_and_utf8_digest() -> None:
    payload = {"msg": "héllo 🌍", "n": 1.0}
    digest = content_sha256(payload)

    assert len(digest) == 64
    assert re.fullmatch(r"[0-9a-f]{64}", digest) is not None
    expected = hashlib.sha256('{"msg":"héllo 🌍","n":1}'.encode("utf-8")).hexdigest()
    assert digest == expected


def test_content_sha256_stable_across_key_order_permutations() -> None:
    perm_1 = {
        "z": 1,
        "\ue000": {"b": [1, {"y": 0.0, "x": 1.0}], "a": "ok"},
        "\U0001f600": True,
        "a": None,
    }
    perm_2 = {
        "a": None,
        "\U0001f600": True,
        "\ue000": {"a": "ok", "b": [1.0, {"x": 1, "y": -0.0}]},
        "z": 1.0,
    }
    perm_3 = {
        "\U0001f600": True,
        "z": 1,
        "a": None,
        "\ue000": {"b": [1, {"x": 1, "y": 0}], "a": "ok"},
    }
    h1 = content_sha256(perm_1)
    h2 = content_sha256(perm_2)
    h3 = content_sha256(perm_3)
    assert h1 == h2 == h3


def test_content_sha256_differs_for_different_content() -> None:
    base = {"a": 1, "items": [1, 2], "flag": True, "text": "\u00e9"}
    base_hash = content_sha256(base)

    variants: list[object] = [
        {"a": 2, "items": [1, 2], "flag": True, "text": "\u00e9"},
        {"b": 1, "items": [1, 2], "flag": True, "text": "\u00e9"},
        {"a": 1, "items": [2, 1], "flag": True, "text": "\u00e9"},
        {"a": 1, "items": [1, 2], "flag": "true", "text": "\u00e9"},
        {"a": 1, "items": [1, 2], "flag": True, "text": "e\u0301"},
    ]
    for variant in variants:
        assert content_sha256(variant) != base_hash


def test_quote_helper_direct_behavior() -> None:
    assert _quote("") == '""'
    assert _quote('a"b\\c\nd') == '"a\\"b\\\\c\\nd"'
    assert _quote("\x00\x1f") == '"\\u0000\\u001f"'
    assert _quote("λ🚀") == '"λ🚀"'
    with pytest.raises(ValueError, match="surrogate"):
        _quote("\ud83d")


def test_float_text_helper_direct_behavior() -> None:
    assert _float_text(0.0) == "0"
    assert _float_text(-0.0) == "0"
    assert _float_text(1.0) == "1"
    assert _float_text(-3.5) == "-3.5"
    assert _float_text(0.1) == "0.1"
    assert _float_text(1e-6) == "0.000001"
    assert _float_text(1e-7) == "1e-7"
    assert _float_text(1e20) == "100000000000000000000"
    assert _float_text(1e21) == "1e+21"
    with pytest.raises(ValueError, match="NaN and infinity"):
        _float_text(float("nan"))
    with pytest.raises(ValueError, match="NaN and infinity"):
        _float_text(float("inf"))
