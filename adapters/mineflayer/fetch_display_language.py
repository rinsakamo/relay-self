"""Optional one-time download of official Java client localization only.

No runtime network fetch, game install, private account or resource-pack data.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
ASSETS = "https://resources.download.minecraft.net/"


def read_json(url, limit, expected=None, size=None):
    def allowed(value):
        u = urlsplit(value)
        return u.scheme == "https" and u.netloc in (
            "piston-meta.mojang.com", "launchermeta.mojang.com", "resources.download.minecraft.net")
    if not allowed(url):
        raise ValueError("unexpected download origin")
    with urlopen(url, timeout=30) as response:
        if not allowed(response.geturl()):
            raise ValueError("unexpected redirect origin")
        data = response.read(limit + 1)
    if (len(data) > limit or size is not None and len(data) != size
            or expected is not None and hashlib.sha1(data).hexdigest() != expected):
        raise ValueError("asset size/hash mismatch")
    return json.loads(data), data


def fetch(root, version, language):
    if not re.fullmatch(r"[0-9][0-9a-z._-]{0,31}", version) or not re.fullmatch(
        r"[a-z]{2,8}(?:[-_][a-z0-9]{2,8}){0,3}", language
    ):
        raise ValueError("invalid version/language")
    manifest, _ = read_json(MANIFEST, 8*1024*1024)
    row = next(r for r in manifest["versions"] if r["id"] == version)
    meta, meta_raw = read_json(row["url"], 2*1024*1024, row["sha1"])
    asset = meta["assetIndex"]
    if meta["id"] != version or not re.fullmatch(r"[0-9a-z._-]{1,64}", asset["id"]):
        raise ValueError("invalid client version")
    index, index_raw = read_json(asset["url"], 16*1024*1024, asset["sha1"], asset["size"])
    obj = index["objects"]["minecraft/lang/"+language+".json"]
    h = obj["hash"]
    if not re.fullmatch(r"[a-f0-9]{40}", h):
        raise ValueError("invalid asset hash")
    _, lang_raw = read_json(ASSETS+h[:2]+"/"+h, 4*1024*1024, h, obj["size"])
    for path, data in (
        (root/"versions"/version/(version+".json"), meta_raw),
        (root/"assets"/"indexes"/(asset["id"]+".json"), index_raw),
        (root/"assets"/"objects"/h[:2]/h, lang_raw),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        # Do not overwrite a conflicting installed resource.
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError("existing asset differs")
        else:
            with path.open("xb") as output:
                output.write(data)
    return {"version": version, "language": language, "version_sha1": row["sha1"],
            "index_sha1": asset["sha1"], "asset_sha1": h, "asset_bytes": len(lang_raw)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--language", required=True)
    args = parser.parse_args()
    print(json.dumps(fetch(args.root, args.version, args.language), ensure_ascii=False))
