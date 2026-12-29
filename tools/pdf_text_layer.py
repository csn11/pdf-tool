from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from pypdf import PageObject, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

_font_cache: dict[tuple[str, str, str], bytes] = {}


def subset_font_bytes(font_path: Path, text: str, base_name: str) -> bytes:
    key = (str(font_path), text, base_name)
    cached = _font_cache.get(key)
    if cached is not None:
        return cached
    font_number = 0 if font_path.suffix.lower() in (".ttc", ".otc") else -1
    font = TTFont(str(font_path), fontNumber=font_number)
    options = subset.Options()
    options.notdef_outline = True
    options.drop_tables += ["meta"]
    subsetter = subset.Subsetter(options=options)
    subsetter.populate(text=text)
    subsetter.subset(font)
    buffer = io.BytesIO()
    font.save(buffer)
    font.close()
    data = buffer.getvalue()
    _font_cache[key] = data
    return data


@dataclass(frozen=True)
class EmbeddedFont:
    font: DictionaryObject
    cid_lookup: dict[str, int]
    width_map: dict[int, float]
    units_per_em: float

    def text_width(self, text: str, size: float) -> float:
        total = 0.0
        for char in text:
            cid = self.cid_lookup.get(char, 0)
            advance = self.width_map.get(cid, self.units_per_em)
            total += advance * size / 1000.0
        if total > 0:
            return total
        fallback = sum(0.55 if ord(char) < 128 else 1.0 for char in text)
        return fallback * size


def embed_type0_font(writer: PdfWriter, font_path: Path, text: str, base_name: str) -> EmbeddedFont:
    subset_bytes = subset_font_bytes(font_path, text, base_name)
    subset_font = TTFont(io.BytesIO(subset_bytes))
    glyph_order = subset_font.getGlyphOrder()
    best_cmap = subset_font.getBestCmap() or {}
    units_per_em = subset_font["head"].unitsPerEm or 1000
    scale = 1000.0 / units_per_em
    head = subset_font["head"]
    hhea = subset_font["hhea"]
    hmtx = subset_font["hmtx"]

    cid_lookup: dict[str, int] = {}
    widths: dict[int, float] = {}
    cid_to_gid = bytearray(b"\x00\x00")
    for ch in text:
        if ch in cid_lookup:
            continue
        glyph_name = best_cmap.get(ord(ch))
        if glyph_name is None or glyph_name not in glyph_order:
            cid_lookup[ch] = 0
            continue
        gid = subset_font.getGlyphID(glyph_name)
        cid = len(cid_to_gid) // 2
        cid_lookup[ch] = cid
        cid_to_gid.extend(gid.to_bytes(2, "big"))
        try:
            advance = float(hmtx[glyph_name][0])
        except KeyError:
            advance = units_per_em
        widths[cid] = advance * scale
    subset_font.close()

    font_file = DecodedStreamObject()
    font_file.set_data(subset_bytes)
    font_file[NameObject("/Length1")] = NumberObject(len(subset_bytes))
    font_file_ref = writer._add_object(font_file)

    descriptor = DictionaryObject()
    descriptor[NameObject("/Type")] = NameObject("/FontDescriptor")
    descriptor[NameObject("/FontName")] = NameObject(base_name)
    descriptor[NameObject("/Flags")] = NumberObject(4)
    descriptor[NameObject("/FontBBox")] = ArrayObject(
        [
            NumberObject(int(head.xMin * scale)),
            NumberObject(int(head.yMin * scale)),
            NumberObject(int(head.xMax * scale)),
            NumberObject(int(head.yMax * scale)),
        ]
    )
    descriptor[NameObject("/ItalicAngle")] = NumberObject(0)
    descriptor[NameObject("/Ascent")] = NumberObject(int(hhea.ascent * scale))
    descriptor[NameObject("/Descent")] = NumberObject(int(hhea.descent * scale))
    descriptor[NameObject("/CapHeight")] = NumberObject(int(hhea.ascent * scale))
    descriptor[NameObject("/StemV")] = NumberObject(80)
    descriptor[NameObject("/FontFile2")] = font_file_ref

    cid_map_stream = DecodedStreamObject()
    cid_map_stream.set_data(bytes(cid_to_gid))
    cid_map_ref = writer._add_object(cid_map_stream)

    w_array = ArrayObject()
    for cid, adv in sorted(widths.items()):
        w_array.append(NumberObject(cid))
        w_array.append(ArrayObject([FloatObject(round(adv, 3))]))

    descendant = DictionaryObject()
    descendant[NameObject("/Type")] = NameObject("/Font")
    descendant[NameObject("/Subtype")] = NameObject("/CIDFontType2")
    descendant[NameObject("/BaseFont")] = NameObject(base_name)
    descendant[NameObject("/CIDSystemInfo")] = DictionaryObject(
        {
            NameObject("/Registry"): TextStringObject("Adobe"),
            NameObject("/Ordering"): TextStringObject("Identity"),
            NameObject("/Supplement"): NumberObject(0),
        }
    )
    descendant[NameObject("/FontDescriptor")] = writer._add_object(descriptor)
    descendant[NameObject("/DW")] = NumberObject(1000)
    descendant[NameObject("/W")] = w_array
    descendant[NameObject("/CIDToGIDMap")] = cid_map_ref

    type0 = DictionaryObject()
    type0[NameObject("/Type")] = NameObject("/Font")
    type0[NameObject("/Subtype")] = NameObject("/Type0")
    type0[NameObject("/BaseFont")] = NameObject(base_name)
    type0[NameObject("/Encoding")] = NameObject("/Identity-H")
    type0[NameObject("/DescendantFonts")] = ArrayObject([writer._add_object(descendant)])

    cid_to_char = {cid: ch for ch, cid in cid_lookup.items() if cid != 0}
    cmap_lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
        f"{len(cid_to_char)} beginbfchar",
    ]
    for cid, ch in sorted(cid_to_char.items()):
        utf16 = ch.encode("utf-16-be").hex().upper()
        cmap_lines.append(f"<{cid:04X}> <{utf16}>")
    cmap_lines.extend(
        [
            "endbfchar",
            "endcmap",
            "CMapName currentdict /CMap defineresource pop",
            "end",
            "end",
        ]
    )
    cmap = DecodedStreamObject()
    cmap.set_data("\n".join(cmap_lines).encode("latin-1"))
    type0[NameObject("/ToUnicode")] = writer._add_object(cmap)
    return EmbeddedFont(type0, cid_lookup, widths, units_per_em)


@dataclass(frozen=True)
class InvisibleRun:
    text: str
    left: float
    bottom: float
    size: float
    target_width: float


def _font_resource(page: PageObject, writer: PdfWriter) -> DictionaryObject:
    resources = page.get("/Resources")
    if isinstance(resources, IndirectObject):
        resources = resources.get_object()
    if isinstance(resources, DictionaryObject):
        page[NameObject("/Resources")] = resources
        return resources
    new_resources = DictionaryObject()
    if isinstance(resources, dict):
        new_resources.update(resources)
    ref = writer._add_object(new_resources)
    page[NameObject("/Resources")] = ref
    return new_resources


_CM_PATTERN = re.compile(
    r"([+-]?\d*\.?\d+)\s+([+-]?\d*\.?\d+)\s+([+-]?\d*\.?\d+)\s+"
    r"([+-]?\d*\.?\d+)\s+([+-]?\d*\.?\d+)\s+([+-]?\d*\.?\d+)\s+cm"
)


def _page_content_matrix(page: PageObject) -> tuple[float, ...] | None:
    """Return the first ``cm`` operator of the page content, if any.

    Scanned PDFs frequently paint their page image inside a top-level
    ``cm`` transformation (e.g. a 0.75 scale with a flipped Y axis). Text
    appended afterwards inherits that matrix, so its coordinates no longer
    match the page space. Detecting the leading matrix lets us cancel it.
    """
    contents = page.get("/Contents")
    if contents is None:
        return None
    streams = contents if isinstance(contents, ArrayObject) else [contents]
    for item in streams:
        try:
            data = item.get_object().get_data()
        except (AttributeError, ValueError):
            return None
        match = _CM_PATTERN.search(data.decode("latin-1", "replace"))
        if match:
            values = tuple(float(v) for v in match.groups())
            return values
        return None
    return None


def _inverse_matrix(matrix: tuple[float, ...]) -> tuple[float, ...] | None:
    a, b, c, d, e, f = matrix
    det = a * d - b * c
    if det == 0:
        return None
    ia = d / det
    ib = -b / det
    ic = -c / det
    id_ = a / det
    ie = -(ia * e + ic * f)
    if_ = -(ib * e + id_ * f)
    return ia, ib, ic, id_, ie, if_


def append_invisible_text_layer(
    writer: PdfWriter,
    page: PageObject,
    runs: list[InvisibleRun],
    font_path: Path,
    *,
    base_name: str = "/OcrCJK",
    font_name: str = "OcrF1",
) -> None:
    if not runs:
        return
    alphabet = "".join(sorted({char for run in runs for char in run.text}, key=ord))
    if not alphabet:
        return
    embedded = embed_type0_font(writer, font_path, alphabet, base_name)
    font_ref = writer._add_object(embedded.font)

    resources = _font_resource(page, writer)
    fonts = resources.get("/Font")
    if isinstance(fonts, IndirectObject):
        fonts = fonts.get_object()
    if isinstance(fonts, DictionaryObject):
        fonts[NameObject(f"/{font_name}")] = font_ref
        resources[NameObject("/Font")] = fonts
    else:
        font_dict = DictionaryObject()
        font_dict[NameObject(f"/{font_name}")] = font_ref
        resources[NameObject("/Font")] = font_dict

    lines: list[str] = ["q"]
    content_matrix = _page_content_matrix(page)
    if content_matrix is not None:
        inverse = _inverse_matrix(content_matrix)
        if inverse is not None:
            ia, ib, ic, id_, ie, if_ = inverse
            lines.append(f"{ia:.6f} {ib:.6f} {ic:.6f} {id_:.6f} {ie:.6f} {if_:.6f} cm")
    for run in runs:
        natural = embedded.text_width(run.text, run.size)
        scale_x = run.target_width / natural if natural > 0 and run.target_width > 0 else 1.0
        hex_value = "".join(f"{embedded.cid_lookup.get(ch, 0):04X}" for ch in run.text)
        lines.append(
            f"BT /{font_name} {run.size:.3f} Tf 3 Tr "
            f"{scale_x:.4f} 0 0 1 {run.left:.3f} {run.bottom:.3f} Tm "
            f"<{hex_value}> Tj ET"
        )
    lines.append("Q")

    stream = DecodedStreamObject()
    stream.set_data("\n".join(lines).encode("latin-1"))
    stream_ref = writer._add_object(stream)

    existing = page.get("/Contents")
    if existing is None:
        page[NameObject("/Contents")] = stream_ref
    elif isinstance(existing, ArrayObject):
        existing.append(stream_ref)
    else:
        page[NameObject("/Contents")] = ArrayObject([existing, stream_ref])
