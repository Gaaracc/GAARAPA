"""Extract lossless embedded chart screenshots by PDF page range from Price Action 笔记.pdf.

Uses only Python stdlib + Pillow (zero extra PDF dependencies).
"""

from __future__ import annotations

import argparse
import io
import re
import zlib
from pathlib import Path
from typing import Any

from PIL import Image


def _extract_stream(obj_body: bytes, objs: dict[int, bytes] | None = None) -> bytes:
    """Extract raw stream bytes using exact /Length when available."""
    hdr, rest = obj_body.split(b"stream", 1)
    if rest.startswith(b"\r\n"):
        rest = rest[2:]
    elif rest.startswith(b"\n"):
        rest = rest[1:]
    elif rest.startswith(b"\r"):
        rest = rest[1:]

    len_ref = re.search(rb"/Length\s+(\d+)\s+0\s+R", hdr)
    len_lit = re.search(rb"/Length\s+(\d+)(?!\s+0\s+R)", hdr)
    if len_lit:
        return rest[: int(len_lit.group(1))]
    if len_ref and objs is not None:
        ref_val = objs.get(int(len_ref.group(1)), b"").strip()
        if ref_val.isdigit():
            return rest[: int(ref_val)]
    end_idx = rest.rfind(b"endstream")
    if end_idx == -1:
        raise ValueError("No endstream found in object.")
    return rest[:end_idx].rstrip(b"\r\n")


def parse_pdf_objects(pdf_bytes: bytes) -> dict[int, bytes]:
    """Parse raw indirect PDF objects AND unpack compressed /ObjStm streams."""
    objs = {
        int(m.group(1)): m.group(2)
        for m in re.finditer(rb"(\d+)\s+0\s+obj\b(.*?)endobj", pdf_bytes, re.S)
    }
    for k, v in list(objs.items()):
        if b"/Type/ObjStm" in v or b"/Type /ObjStm" in v:
            hdr = v.split(b"stream", 1)[0]
            raw_s = _extract_stream(v, objs)
            raw = zlib.decompress(raw_s) if b"/FlateDecode" in hdr else raw_s
            n = int(re.search(rb"/N\s+(\d+)", hdr).group(1))
            first = int(re.search(rb"/First\s+(\d+)", hdr).group(1))
            idx_nums = [int(x) for x in raw[:first].split()]
            body = raw[first:]
            for i in range(n):
                oid = idx_nums[2 * i]
                off = idx_nums[2 * i + 1]
                end = idx_nums[2 * (i + 1) + 1] if i + 1 < n else len(body)
                objs[oid] = body[off:end]
    return objs


def collect_page_order(pdf_bytes: bytes, objs: dict[int, bytes]) -> list[int]:
    """Return ordered list of /Page object IDs matching 1-based page numbers."""
    root_m = re.search(rb"/Root\s+(\d+)\s+0\s+R", pdf_bytes)
    if not root_m:
        raise RuntimeError("Could not locate PDF /Root catalog.")
    cat = objs[int(root_m.group(1))]
    pages_m = re.search(rb"/Pages\s+(\d+)\s+0\s+R", cat)
    if not pages_m:
        raise RuntimeError("Could not locate /Pages tree.")

    ordered: list[int] = []

    def walk(obj_id: int) -> None:
        body = objs.get(obj_id, b"")
        if re.search(rb"/Type\s*/Pages\b", body):
            km = re.search(rb"/Kids\s*\[([^\]]+)\]", body, re.S)
            if km:
                for kid in re.findall(rb"(\d+)\s+0\s+R", km.group(1)):
                    walk(int(kid))
        elif re.search(rb"/Type\s*/Page\b", body):
            ordered.append(obj_id)

    walk(int(pages_m.group(1)))
    return ordered


def decode_pdf_image(obj_id: int, objs: dict[int, bytes]) -> Image.Image:
    """Decode a PDF Image XObject (/DCTDecode or /FlateDecode) into a Pillow Image."""
    body = objs[obj_id]
    header = body.split(b"stream", 1)[0]
    w = int(re.search(rb"/Width\s+(\d+)", header).group(1))
    h = int(re.search(rb"/Height\s+(\d+)", header).group(1))
    raw = _extract_stream(body, objs)

    if b"/DCTDecode" in header:
        return Image.open(io.BytesIO(raw)).convert("RGB")

    if b"/FlateDecode" in header:
        decompressed = zlib.decompress(raw)
        bpc_m = re.search(rb"/BitsPerComponent\s+(\d+)", header)
        bpc = int(bpc_m.group(1)) if bpc_m else 8
        idx_m = re.search(rb"/Indexed\s*/DeviceRGB\s+(\d+)\s+(\d+)\s+0\s+R", header)
        cs_indexed = idx_m is not None
        cs_rgb = (b"/DeviceRGB" in header) and not cs_indexed
        cs_gray = b"/DeviceGray" in header
        # Check for PNG predictor (Predictor >= 10)
        pred_m = re.search(rb"/Predictor\s+(\d+)", header)
        predictor = int(pred_m.group(1)) if pred_m else 1
        channels = 1 if (cs_indexed or cs_gray) else (3 if cs_rgb else 3)

        if predictor >= 10:
            # Unfilter PNG scanlines (filter byte + row bytes)
            bpp = max(1, (channels * bpc) // 8)
            stride = w * bpp
            out = bytearray(h * stride)
            pos = 0
            for row in range(h):
                ftype = decompressed[pos]
                pos += 1
                row_data = decompressed[pos : pos + stride]
                pos += stride
                row_start = row * stride
                prev_start = (row - 1) * stride
                for i in range(stride):
                    x = row_data[i]
                    a = out[row_start + i - bpp] if i >= bpp else 0
                    b = out[prev_start + i] if row > 0 else 0
                    c = out[prev_start + i - bpp] if (row > 0 and i >= bpp) else 0
                    if ftype == 0:
                        val = x
                    elif ftype == 1:
                        val = (x + a) & 0xFF
                    elif ftype == 2:
                        val = (x + b) & 0xFF
                    elif ftype == 3:
                        val = (x + ((a + b) >> 1)) & 0xFF
                    elif ftype == 4:
                        p = a + b - c
                        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                        pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                        val = (x + pr) & 0xFF
                    else:
                        val = x
                    out[row_start + i] = val
            pixel_bytes = bytes(out)
        else:
            pixel_bytes = decompressed

        if cs_indexed and idx_m is not None:
            pal_id = int(idx_m.group(2))
            pal_body = objs[pal_id]
            pal_hdr = pal_body.split(b"stream", 1)[0]
            pal_raw = _extract_stream(pal_body, objs)
            pal_bytes = zlib.decompress(pal_raw) if b"/FlateDecode" in pal_hdr else pal_raw
            if len(pal_bytes) < 768:
                pal_bytes = pal_bytes + b"\x00" * (768 - len(pal_bytes))
            img = Image.frombytes("P", (w, h), pixel_bytes[: w * h])
            img.putpalette(pal_bytes[:768])
            return img.convert("RGB")

        mode = "RGB" if channels == 3 else "L"
        img = Image.frombytes(mode, (w, h), pixel_bytes[: w * h * channels])
        return img.convert("RGB")

    raise ValueError(f"Unsupported PDF image filter for object {obj_id}: {header[:200]!r}")


def find_watermark_ids(page_order: list[int], objs: dict[int, bytes]) -> set[int]:
    """Identify repeated watermark image object IDs appearing on >50 pages."""
    counts: dict[int, int] = {}
    for pid in page_order:
        v = objs[pid]
        for ref in set(int(r) for r in re.findall(rb"(\d+)\s+0\s+R", v)):
            if ref in objs and re.search(rb"/Subtype\s*/Image\b", objs[ref]):
                counts[ref] = counts.get(ref, 0) + 1
    return {k for k, c in counts.items() if c > 50}


def extract_pages(
    pdf_path: Path,
    out_dir: Path,
    start_page: int,
    end_page: int,
    name_prefix: str = "CASE",
) -> list[dict[str, Any]]:
    """Extract all non-watermark chart images for [start_page, end_page]."""
    pdf_bytes = pdf_path.read_bytes()
    objs = parse_pdf_objects(pdf_bytes)
    page_order = collect_page_order(pdf_bytes, objs)
    watermarks = find_watermark_ids(page_order, objs)
    out_dir.mkdir(parents=True, exist_ok=True)

    extracted: list[dict[str, Any]] = []
    for pno in range(start_page, end_page + 1):
        pid = page_order[pno - 1]
        v = objs[pid]
        seen: set[int] = set()
        img_refs: list[int] = []
        for r in re.findall(rb"(\d+)\s+0\s+R", v):
            rid = int(r)
            if rid in seen or rid in watermarks:
                continue
            if rid in objs and re.search(rb"/Subtype\s*/Image\b", objs[rid]):
                seen.add(rid)
                img_refs.append(rid)

        fig_idx = 0
        for rid in img_refs:
            img = decode_pdf_image(rid, objs)
            if img.width < 80 or img.height < 80:
                continue
            fig_idx += 1
            fname = f"{name_prefix}-p{pno:03d}-fig{fig_idx}.png"
            out_path = out_dir / fname
            img.save(out_path, format="PNG")
            extracted.append(
                {
                    "page": pno,
                    "fig_index": fig_idx,
                    "obj_id": rid,
                    "width": img.width,
                    "height": img.height,
                    "path": str(out_path),
                }
            )
    return extracted


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract chart PNGs from Price Action 笔记.pdf")
    parser.add_argument("--pdf", default="Price Action 笔记.pdf")
    parser.add_argument("--out-dir", default="knowledge/cases")
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--end", type=int, required=True)
    parser.add_argument("--prefix", default="CASE")
    args = parser.parse_args()

    items = extract_pages(
        pdf_path=Path(args.pdf),
        out_dir=Path(args.out_dir),
        start_page=args.start,
        end_page=args.end,
        name_prefix=args.prefix,
    )
    print(f"Extracted {len(items)} chart images from pages {args.start}-{args.end}:")
    for it in items:
        print(f"  p.{it['page']:03d} fig{it['fig_index']} ({it['width']}x{it['height']}) -> {it['path']}")


if __name__ == "__main__":
    main()
