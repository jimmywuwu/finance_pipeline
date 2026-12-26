"""Raw payload storage: byte-exact, content-addressed, never overwritten.

The first payload of a target is stored whole (gzip) and becomes its base. A later payload is stored as a zstd patch
against that base when this is clearly smaller; otherwise it is stored whole and becomes the new base. Patches always
refer to a whole object, never to another patch, so reading needs at most two objects. Every read checks the sha256.
"""
from __future__ import annotations

import gzip
import hashlib
import json

import zstandard as zstd

from .storage import Store

WORTH_IT = 0.5  # keep a patch only when it is at most this fraction of the whole object


class CorruptRaw(Exception):
    pass


def _dict(base: bytes) -> zstd.ZstdCompressionDict:
    return zstd.ZstdCompressionDict(base, dict_type=zstd.DICT_TYPE_RAWCONTENT)


def make_patch(base: bytes, body: bytes) -> bytes:
    window = min(27, max(20, (len(base) + len(body)).bit_length()))  # the window has to reach back over the whole base
    params = zstd.ZstdCompressionParameters.from_level(12, window_log=window, enable_ldm=True)
    return zstd.ZstdCompressor(dict_data=_dict(base), compression_params=params).compress(body)


def apply_patch(base: bytes, patch: bytes, size: int) -> bytes:
    return zstd.ZstdDecompressor(dict_data=_dict(base), max_window_size=1 << 27).decompress(patch, max_output_size=size)


def meta_key(source: str, sha: str) -> str:
    return f"raw/{source}/{sha[:2]}/{sha}.meta.json"


class RawStore:
    def __init__(self, store: Store):
        self.store = store

    def meta(self, source: str, sha: str) -> dict | None:
        k = meta_key(source, sha)
        return json.loads(self.store.get(k)) if self.store.exists(k) else None

    def put(self, source: str, target: str, sha: str, body: bytes, ext: str, info: dict) -> tuple[dict, bool]:
        """Stores the payload unless it is already there. Returns its meta record and whether it is new."""
        meta = self.meta(source, sha)
        if meta:
            return meta, False
        stem, base_key = f"raw/{source}/{sha[:2]}/{sha}", f"state/_raw/{source}/{target}.json"
        whole, base_sha = gzip.compress(body, mtime=0), None
        data, key = whole, f"{stem}.{ext}.gz"
        if self.store.exists(base_key):
            base_sha = json.loads(self.store.get(base_key))["sha256"]
            try:
                patch = make_patch(self.get(source, base_sha), body)
            except CorruptRaw:  # do not build on a damaged base; `reparse` reports it
                patch = whole
            if len(patch) <= WORTH_IT * len(whole):
                data, key = patch, f"{stem}.{ext}.patch.zst"
            else:
                base_sha = None
        self.store.put(key, data)
        meta = {**info, "source": source, "sha256": sha, "target": target, "ext": ext, "bytes": len(body),
                "raw_key": key, "stored_bytes": len(data), "base_sha256": base_sha}
        self.store.put(meta_key(source, sha), json.dumps(meta).encode())  # written after the payload: it makes it count
        if base_sha is None:
            self.store.put(base_key, json.dumps({"sha256": sha}).encode(), overwrite=True)
        return meta, True

    def get(self, source: str, sha: str) -> bytes:
        meta = self.meta(source, sha)
        if meta is None:
            raise CorruptRaw(f"no raw object {source}/{sha}")
        try:
            data = self.store.get(meta.get("raw_key") or f"raw/{source}/{sha[:2]}/{sha}.{meta['ext']}.gz")
            base = meta.get("base_sha256")
            body = apply_patch(self.get(source, base), data, meta["bytes"]) if base else gzip.decompress(data)
        except (OSError, EOFError, zstd.ZstdError) as e:
            raise CorruptRaw(f"{source}/{sha}: {e!r}") from e
        if hashlib.sha256(body).hexdigest() != sha:
            raise CorruptRaw(f"{source}/{sha}: content does not match its hash")
        return body
