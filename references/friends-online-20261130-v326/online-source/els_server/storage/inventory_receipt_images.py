"""Store a qualified receipt's after image using the original before image."""
from hashlib import sha256
from uuid import UUID

from compression import zstd

from els_server.storage.packed_receipt_fields import pack, packet, text


_PAIR = b"\xffIR1"
_CHECK_BYTES = 16
_DICT_BYTES = 128 * 1024
_MIN_BYTES = 384
_MIN_SAVING = 64


_FAMILIES = {
    0x104: frozenset((None, "pet-bag")),  # Personal bank and pet inventory.
    0x370: frozenset((None,)),           # Single inventory category sorting.
    0x551: frozenset((None,)),           # Shared or personal bank transfer.
    0x6E7: frozenset(("artifact-conversion", "artifact-spirit")),
    0x9CF: frozenset(("artifact-slot",)),
}


def classified(operation, owner, kind):
    families = _FAMILIES.get(kind)
    return families is not None and matches_session(operation, owner, families)


def matches_session(operation, owner, families):
    if type(operation) is not str:
        return False
    parts = operation.split(":")
    if len(parts) == 3:
        session, who, request = parts
        family = None
    elif len(parts) == 4:
        session, family, who, request = parts
    else:
        return False
    if (family not in families or who != str(owner)
            or not request.isascii() or not request.isdecimal() or not 1 <= len(request) <= 10):
        return False
    sequence = int(request)
    if request != str(sequence) or not 0 < sequence < 2**32:
        return False
    try:
        identifier = UUID(session)
    except ValueError:
        return False
    return identifier.version == 4 and session == str(identifier)


def _raw(value):
    return value.encode("utf-8") if type(value) is str else packet(value)


def is_paired(value):
    return type(value) is bytes and value.startswith(_PAIR)


def _prefix(before):
    return _PAIR + sha256(before).digest()[:_CHECK_BYTES]


def _decode_paired(original, after):
    prefix = _prefix(original)
    if not after.startswith(prefix):
        raise ValueError("Inventory receipt before-image checksum mismatch")
    frame = after[len(prefix):]
    if frame:
        dictionary = zstd.ZstdDict(original[-_DICT_BYTES:], is_raw=True)
        try:
            original = zstd.decompress(frame, zstd_dict=dictionary)
        except zstd.ZstdError as exc:
            raise ValueError("Inventory receipt after-image checksum or frame mismatch") from exc
    return original.decode("utf-8")


def read_after(before, after):
    """Use the exact before image from the same receipt; accept legacy TEXT and Zstd."""
    return _decode_paired(_raw(before), after) if is_paired(after) else text(after)


def read_images(before, after):
    if not is_paired(after):
        return text(before), text(after)
    original = _raw(before)
    return original.decode("utf-8"), _decode_paired(original, after)


def pack_after(before, after, *, level=1):
    """Return a smaller after image or its original representation."""
    if is_paired(after) or (type(after) is str and len(after) < _MIN_BYTES):
        return after
    original = _raw(before)
    result = _raw(after)
    if len(original) < _MIN_BYTES or len(result) < _MIN_BYTES:
        return after
    independent = pack(after, level=level) if type(after) is str else after
    prefix = _prefix(original)
    if result == original:
        paired = prefix
    else:
        dictionary = zstd.ZstdDict(original[-_DICT_BYTES:], is_raw=True)
        options = {zstd.CompressionParameter.compression_level: level, zstd.CompressionParameter.checksum_flag: 1}
        paired = prefix + zstd.compress(result, options=options, zstd_dict=dictionary)
    independent_bytes = len(result) if type(independent) is str else len(independent)
    if independent_bytes - len(paired) >= _MIN_SAVING:
        return paired
    return independent
