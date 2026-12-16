#!/usr/bin/env python3
"""
Ultra-compact PDF optimizer.

Rasterizes text pages to 1-bit JBIG2 and preserves pages with color as original vector.

Requirements:
  - Ghostscript (`gs`)
  - jbig2enc (`jbig2`); if missing, the script tries to clone/build it
  - Python packages: pikepdf, pillow, numpy
    (pip install pikepdf pillow numpy)

Usage:
  python3 ultra_compact_pdf.py "input.pdf" -o "output.pdf"
  python3 ultra_compact_pdf.py "input.pdf" -o "output.pdf" --dpi 300 --workers 12
"""

import argparse
import concurrent.futures
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pikepdf
from PIL import Image


def run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace")[-3000:]
        raise RuntimeError("Command failed:\n  %s\n%s" % (" ".join(map(str, cmd)), err))
    return p


def ensure_jbig2(path_arg=None):
    if path_arg:
        p = Path(path_arg)
        if not (p.is_file() and os.access(p, os.X_OK)):
            raise RuntimeError("The specified jbig2 binary is not executable: %s" % p)
        return str(p)

    found = shutil.which("jbig2")
    if found:
        return found

    cache = Path.home() / ".cache" / "ultra_compact_pdf" / "jbig2enc"
    binp = cache / "src" / "jbig2"
    if binp.is_file() and os.access(binp, os.X_OK):
        return str(binp)

    print("[*] jbig2enc not found; cloning and building...", file=sys.stderr)
    cache.parent.mkdir(parents=True, exist_ok=True)
    if not (cache / ".git").exists():
        run(["git", "clone", "--depth", "1", "https://github.com/agl/jbig2enc.git", str(cache)])
    if not (cache / "configure").exists():
        run(["./autogen.sh"], cwd=cache)
    run(["./configure"], cwd=cache)
    run(["make", "-j%d" % (os.cpu_count() or 2)], cwd=cache)
    if not binp.is_file():
        raise RuntimeError("Failed to build jbig2enc")
    return str(binp)


def render_chunks(pdf_path, page_count, device, dpi, out_dir, workers):
    """Render the PDF with Ghostscript in parallel chunks and return {page: png_path}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    nchunks = max(1, min(workers, page_count))
    chunk_size = math.ceil(page_count / nchunks)
    jobs = []
    for ci in range(nchunks):
        first = ci * chunk_size + 1
        if first > page_count:
            break
        last = min(page_count, first + chunk_size - 1)
        d = out_dir / ("c%d" % ci)
        d.mkdir(parents=True, exist_ok=True)
        prefix = str(d / "p%04d.png")
        cmd = [
            "gs", "-q", "-dNOPAUSE", "-dBATCH",
            "-sDEVICE=%s" % device,
            "-r%s" % dpi,
            "-dFirstPage=%d" % first,
            "-dLastPage=%d" % last,
            "-sOutputFile=%s" % prefix,
            str(pdf_path),
        ]
        jobs.append((ci, first, last, d, cmd))

    def work(job):
        ci, first, last, d, cmd = job
        run(cmd)
        return ci, first, last, d

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        results = list(ex.map(work, jobs))

    mapping = {}
    for ci, first, last, d in sorted(results):
        for page in range(first, last + 1):
            local = page - first + 1
            f = d / ("p%04d.png" % local)
            if not f.is_file():
                raise RuntimeError("Ghostscript did not produce page %d: %s" % (page, f))
            mapping[page] = f
    return mapping


def detect_color_pages(pdf_path, page_count, tmp_dir, workers):
    """Detect pages containing color by rendering at low resolution (not used in the final PDF)."""
    low = render_chunks(pdf_path, page_count, "png16m", 72, tmp_dir / "scan", workers)
    color_pages = []
    for page in range(1, page_count + 1):
        im = np.asarray(Image.open(low[page]).convert("RGB")).astype(np.int16)
        mx = im.max(axis=2)
        mn = im.min(axis=2)
        colored = int((((mx - mn) > 20) & (mn < 245)).sum())
        if colored > 20:
            color_pages.append(page)
        else:
            # Remove temporary low-resolution PNG
            try:
                low[page].unlink()
            except OSError:
                pass
    return color_pages


def build_jbig2_pdf(out_path, sym_bytes, page_files, media_boxes):
    """Build a PDF with one JBIG2 image per page (no external dependencies)."""
    objects = []

    def add(body):
        objects.append(body)
        return len(objects)  # 1-based IDs

    add(b"")  # 1 Catalog
    add(b"")  # 2 Pages

    globals_id = add(
        b"<</Length %d>>\nstream\n" % len(sym_bytes) + sym_bytes + b"\nendstream"
    )

    kids = []
    for page_file, mb in zip(page_files, media_boxes):
        data = Path(page_file).read_bytes()
        iw, ih, xres, yres = struct.unpack(">IIII", data[11:27])

        img_dict = (
            "<</Type /XObject /Subtype /Image /Width %d /Height %d "
            "/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /JBIG2Decode "
            "/DecodeParms <</JBIG2Globals %d 0 R>> /Length %d>>"
            % (iw, ih, globals_id, len(data))
        ).encode("ascii")
        img_id = add(img_dict + b"\nstream\n" + data + b"\nendstream")

        w = float(mb[2]) - float(mb[0])
        h = float(mb[3]) - float(mb[1])
        content = ("q %.4f 0 0 %.4f 0 0 cm /Im0 Do Q\n" % (w, h)).encode("ascii")
        content_id = add(
            ("<</Length %d>>\nstream\n" % len(content)).encode("ascii")
            + content
            + b"endstream"
        )

        page_body = (
            "<</Type /Page /Parent 2 0 R "
            "/MediaBox [%g %g %g %g] "
            "/Resources <</ProcSet [/PDF /ImageB /ImageC /ImageI] "
            "/XObject <</Im0 %d 0 R>>>> /Contents %d 0 R>>"
            % (
                float(mb[0]), float(mb[1]), float(mb[2]), float(mb[3]),
                img_id, content_id,
            )
        ).encode("ascii")
        kids.append(add(page_body))

    objects[0] = b"<</Type /Catalog /Pages 2 0 R>>"
    objects[1] = (
        "<</Type /Pages /Count %d /Kids [%s]>>"
        % (len(kids), " ".join("%d 0 R" % k for k in kids))
    ).encode("ascii")

    with open(out_path, "wb") as out:
        out.write(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0] * (len(objects) + 1)
        for i, body in enumerate(objects, start=1):
            offsets[i] = out.tell()
            out.write(("%d 0 obj\n" % i).encode("ascii"))
            out.write(body)
            out.write(b"\nendobj\n")
        xref = out.tell()
        out.write(("xref\n0 %d\n" % (len(objects) + 1)).encode("ascii"))
        out.write(b"0000000000 65535 f \n")
        for i in range(1, len(objects) + 1):
            out.write(("%010d 00000 n \n" % offsets[i]).encode("ascii"))
        out.write(
            (
                "trailer\n<</Size %d /Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n"
                % (len(objects) + 1, xref)
            ).encode("ascii")
        )


def main():
    ap = argparse.ArgumentParser(description="Extreme PDF optimizer using JBIG2 + vector for colored pages")
    ap.add_argument("input", help="Input PDF")
    ap.add_argument("-o", "--output", help="Output PDF (default: '<input stem> optimized.pdf')")
    ap.add_argument("--dpi", type=int, default=300, help="Resolution for text pages (default: 300)")
    ap.add_argument("--workers", type=int, default=min(12, os.cpu_count() or 4), help="Parallel Ghostscript workers")
    ap.add_argument("--jbig2", help="Path to the jbig2 binary from jbig2enc")
    ap.add_argument("--keep-temp", action="store_true", help="Keep temporary files")
    args = ap.parse_args()

    input_pdf = Path(args.input).expanduser().resolve()
    if not input_pdf.is_file():
        raise SystemExit("File not found: %s" % input_pdf)

    if args.output:
        output_pdf = Path(args.output).expanduser().resolve()
    else:
        output_pdf = input_pdf.with_name(input_pdf.stem + " optimized.pdf")
    if output_pdf == input_pdf:
        raise SystemExit("Output cannot be the same file as input (to avoid overwriting the original).")
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    jbig2_bin = ensure_jbig2(args.jbig2)

    src = pikepdf.open(str(input_pdf))
    page_count = len(src.pages)
    media_boxes = []
    for p in src.pages:
        mb = p.MediaBox
        media_boxes.append([float(mb[0]), float(mb[1]), float(mb[2]), float(mb[3])])
    print("[*] Pages: %d" % page_count, file=sys.stderr)

    tmp = Path(tempfile.mkdtemp(prefix="ultra_compact_pdf_"))
    try:
        print("[*] Detecting colored pages (72 dpi)...", file=sys.stderr)
        color_pages = detect_color_pages(input_pdf, page_count, tmp, args.workers)
        color_set = set(color_pages)
        noncolor_pages = [p for p in range(1, page_count + 1) if p not in color_set]
        print("[*] Colored pages (preserved as vector): %d" % len(color_pages), file=sys.stderr)
        print("[*] Text pages (JBIG2): %d" % len(noncolor_pages), file=sys.stderr)

        sym_bytes = b""
        page_files = []
        if noncolor_pages:
            print("[*] Rendering text pages at %d dpi..." % args.dpi, file=sys.stderr)
            hi = render_chunks(input_pdf, page_count, "pnggray", args.dpi, tmp / "hi", args.workers)
            jb_inputs = [str(hi[p]) for p in noncolor_pages]

            print("[*] Encoding %d pages with JBIG2 (this may take a while)..." % len(noncolor_pages), file=sys.stderr)
            jb_dir = tmp / "jbig2"
            jb_dir.mkdir(parents=True, exist_ok=True)
            run([jbig2_bin, "-s", "-p", "-b", "book"] + jb_inputs, cwd=jb_dir)
            sym_file = jb_dir / "book.sym"
            if not sym_file.is_file():
                raise RuntimeError("jbig2enc did not generate book.sym")
            sym_bytes = sym_file.read_bytes()
            page_files = [jb_dir / ("book.%04d" % i) for i in range(len(noncolor_pages))]
            missing = [f for f in page_files if not f.is_file()]
            if missing:
                raise RuntimeError("Missing JBIG2 pages: %s" % missing[:3])

        print("[*] Assembling final PDF...", file=sys.stderr)
        jb_pdf = tmp / "jbig2_only.pdf"
        build_jbig2_pdf(
            jb_pdf,
            sym_bytes,
            page_files,
            [media_boxes[p - 1] for p in noncolor_pages],
        )
        base = pikepdf.open(str(jb_pdf))

        out = pikepdf.new()
        jb_idx = 0
        for page in range(1, page_count + 1):
            if page in color_set:
                out.pages.append(src.pages[page - 1])
            else:
                out.pages.append(base.pages[jb_idx])
                jb_idx += 1
        out.save(str(output_pdf), min_version="1.5")

        size_in = input_pdf.stat().st_size
        size_out = output_pdf.stat().st_size
        print(
            "[OK] %s\n     %.2f MB -> %.2f MB (%.1f%% of original)"
            % (output_pdf, size_in / 1e6, size_out / 1e6, 100.0 * size_out / max(1, size_in)),
            file=sys.stderr,
        )
    finally:
        if args.keep_temp:
            print("[*] Temporary files kept in: %s" % tmp, file=sys.stderr)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
