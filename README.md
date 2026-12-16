# ultrapdfcompressor

Extreme PDF compressor: rasterizes text pages to 1-bit JBIG2 (300 dpi by default) and preserves pages containing color as their original vector content.

In a real-world test, a 450 MB, 1,596-page scanned/vector genealogy book was reduced to **19.6 MB** (about 4.4% of the original size) while keeping every page and all colored charts intact as vector graphics.

## How it works

1. Renders the PDF at 72 dpi to detect pages that contain color.
2. Preserves those colored pages as original vector pages (lossless, no rasterization).
3. Renders all other pages to 300 dpi grayscale PNGs with Ghostscript.
4. Compresses the grayscale pages using JBIG2 symbol mode with `jbig2enc`, sharing a global symbol table across the whole document.
5. Assembles a clean PDF 1.5 mixing the JBIG2 pages and the original vector color pages using `pikepdf`.

## Requirements

- Linux (tested)
- [Ghostscript](https://www.ghostscript.com/) (`gs`)
- [jbig2enc](https://github.com/agl/jbig2enc) (`jbig2`). If it is not installed, the script clones and builds it automatically into `~/.cache/ultra_compact_pdf/jbig2enc`.
  Automatic building requires `git`, `gcc`/`g++`, `make`, `autoconf`, `automake`, `pkg-config` and the Leptonica development headers (`leptonica`).
- Python 3.10+ with the packages in [`requirements.txt`](requirements.txt)

## Installation

```bash
git clone https://github.com/blaisewf/ultrapdfcompressor.git
cd ultrapdfcompressor

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
python3 ultra_compact_pdf.py input.pdf -o output.pdf
```

If `-o` is omitted, the output is written next to the input as `<input stem> optimized.pdf`.

### Options

| Option | Default | Description |
| --- | --- | --- |
| `-o`, `--output` | `<input stem> optimized.pdf` | Output PDF path |
| `--dpi` | `300` | Resolution used to rasterize text pages |
| `--workers` | `min(12, CPU count)` | Number of parallel Ghostscript workers |
| `--jbig2` | auto | Path to the `jbig2` binary from `jbig2enc` |
| `--keep-temp` | off | Keep temporary render and JBIG2 files |

## Notes

- Text pages are converted to 1-bit images, so they are no longer selectable/searchable text. The default 300 dpi keeps small print crisp.
- Pages detected as colored are kept as their original vector content, preserving color and sharpness exactly.
- The output PDF is unencrypted.
- If a document has many large colored pages, the final size will be dominated by those original pages.

## License

No license has been specified yet.
