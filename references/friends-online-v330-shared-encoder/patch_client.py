"""Apply one shared-encoder change to a verified V329 online client archive."""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

PARENT_ARCHIVE = "c0186f621a4f483a171e578a8961687b6fd8a7ffa019aa74add59aa8eb29e310"
PARENT_SUPPORT = "373e6aacb3700b0051bc79329956a0b0f8f091bdda3d6d298662d3b694fafa0b"
SUPPORT = "tools/native_support.json"
BINDINGS = ("tools/native_support.py", "tools/client_compatibility_profiles.json")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replace_once(text, original, updated):
    if text.count(original) != 1:
        raise ValueError(f"Expected one exact source anchor: {original}")
    return text.replace(original, updated, 1)


def patch_template(template, helper):
    original_group_check = (
        " for(const [r,h]of Object.entries(pins))if(hex(M.base.add(+r),"
        "h.length/2)!==h)throw Error('Group wear native identity '+r);"
    )
    checked_group_pins = """ for(const [r,h]of Object.entries(pins)){
  if(+r===0x680b50)elsSharedEventEncoder.verify(M.base);
  else if(hex(M.base.add(+r),h.length/2)!==h)throw Error('Group wear native identity '+r);
 }"""
    changes = (
        ("function installElsEquipmentPagePurchase(pins) {", helper.rstrip() + "\n\nfunction installElsEquipmentPagePurchase(pins) {"),
        ('installElsEquipmentPagePurchase([[6818640,"48895c2408574883ec20488b"],', 'installElsEquipmentPagePurchase(['),
        ("return Interceptor.attach(base.add(0x680b50), {", "return elsSharedEventEncoder.attach(base, {"),
        ("hooks.push(Interceptor.attach(module.base.add(0x680b50),{", "hooks.push(elsSharedEventEncoder.attach(module.base,{"),
        ("hooks.push(Interceptor.attach(M.base.add(0x680b50),{", "hooks.push(elsSharedEventEncoder.attach(M.base,{"),
        (original_group_check, checked_group_pins),
    )
    changed = template
    for original, updated in changes:
        changed = replace_once(changed, original, updated)
    return changed


def build_delta(archive, helper):
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != PARENT_ARCHIVE:
            raise ValueError("Unexpected V329 client archive")
    with ZipFile(archive) as bundle:
        original = {name: bundle.read(name) for name in (SUPPORT, *BINDINGS)}
    if sha(original[SUPPORT]) != PARENT_SUPPORT:
        raise ValueError("Unexpected V329 native support file")
    # Preserve every other JSON byte, including the release's serialization.
    raw = original[SUPPORT].decode("utf8")
    template = json.loads(raw)["scripts"]["native_login_template"]
    updated = patch_template(template, helper)
    for ascii_only in (False, True):
        anchor = json.dumps(template, ensure_ascii=ascii_only)
        if raw.count(anchor) == 1:
            break
    else:
        raise ValueError("Unexpected native support template encoding")
    data = replace_once(raw, anchor, json.dumps(updated, ensure_ascii=ascii_only)).encode("utf8")
    after = sha(data)
    result = {SUPPORT: data}
    for name in BINDINGS:
        result[name] = replace_once(original[name].decode("utf8"), PARENT_SUPPORT, after).encode("utf8")
    return original, result


if __name__ == "__main__":
    home = Path(__file__).resolve().parent
    publication = home.parent / "v329-launcher-upgrade-bridge" / "publication"
    binding = json.loads((publication / "build.json").read_bytes())["signed_bindings"]["client"]
    old, updated = build_delta(Path(binding["archive"]["path"]), (home / "shared_event_encoder.js").read_text("utf-8-sig"))
    for name, raw in updated.items():
        target = home / "client" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    manifest = {name: {"parent_sha256": sha(old[name]), "sha256": sha(raw), "size": len(raw)}
                for name, raw in updated.items()}
    (home / "delta.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
    print(json.dumps(manifest))
