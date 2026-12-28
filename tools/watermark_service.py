from __future__ import annotations

import io
import math
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.errors import PyPdfError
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

from file_manager import save_pdf_bytes
from tools.common import parse_ranges, unique_target

WATERMARK_DIR_NAME = "watermark"
OUTPUT_SUFFIX = "_W"

_cmap_cache: dict[str, bytes] = {}


class WatermarkError(Exception):
    pass


POSITION_CHOICES = (
    "top_left",
    "top_center",
    "top_right",
    "mid_left",
    "mid_center",
    "mid_right",
    "bottom_left",
    "bottom_center",
    "bottom_right",
    "tile",
)

OPACITY_CHOICES = {
    "1.0": 1.0,
    "0.75": 0.75,
    "0.5": 0.5,
    "0.25": 0.25,
}

ROTATION_CHOICES = (0, 45, 90, 135, 180, 225, 270, 315, 360)

LAYER_CHOICES = ("background", "foreground")


COMMON_CJK_FONTS: tuple[dict[str, object], ...] = (
    {
        "key": "heiti",
        "paths": [
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ],
    },
    {
        "key": "msyh",
        "paths": [
            "C:/Windows/Fonts/msyh.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ],
    },
    {
        "key": "songti",
        "paths": [
            "C:/Windows/Fonts/simsun.ttc",
            "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        ],
    },
    {
        "key": "kaiti",
        "paths": [
            "C:/Windows/Fonts/simkai.ttf",
            "/usr/share/fonts/truetype/arphic/ukai.ttc",
        ],
    },
    {
        "key": "fangsong",
        "paths": [
            "C:/Windows/Fonts/simfang.ttf",
            "/usr/share/fonts/truetype/arphic/uming.ttc",
        ],
    },
    {
        "key": "lishu",
        "paths": [
            "C:/Windows/Fonts/simli.ttf",
        ],
    },
    {
        "key": "youyuan",
        "paths": [
            "C:/Windows/Fonts/simyou.ttf",
        ],
    },
    {
        "key": "dengxian",
        "paths": [
            "C:/Windows/Fonts/deng.ttf",
        ],
    },
    {
        "key": "stkaiti",
        "paths": [
            "C:/Windows/Fonts/STKAITI.TTF",
            "/Library/Fonts/Kaiti.ttc",
        ],
    },
    {
        "key": "stsong",
        "paths": [
            "C:/Windows/Fonts/STSONG.TTF",
        ],
    },
    {
        "key": "stfangso",
        "paths": [
            "C:/Windows/Fonts/STFANGSO.TTF",
        ],
    },
    {
        "key": "fzstk",
        "paths": [
            "C:/Windows/Fonts/FZSTK.TTF",
        ],
    },
    {
        "key": "fzytk",
        "paths": [
            "C:/Windows/Fonts/FZYTK.TTF",
        ],
    },
    {
        "key": "stcaiyun",
        "paths": [
            "C:/Windows/Fonts/STCAIYUN.TTF",
        ],
    },
    {
        "key": "noto_sans_sc",
        "paths": [
            "C:/Windows/Fonts/NotoSansSC-VF.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ],
    },
    {
        "key": "noto_serif_sc",
        "paths": [
            "C:/Windows/Fonts/NotoSerifSC-VF.ttf",
            "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        ],
    },
)


def _override_paths(overrides: dict[str, object] | None, key: str) -> list[str] | None:
    if not overrides:
        return None
    raw = overrides.get(key)
    if raw is None:
        return None
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if isinstance(raw, dict):
        paths = raw.get("paths")
        if isinstance(paths, list):
            return [str(item) for item in paths]
    return None


def _merged_font_entries(overrides: dict[str, object] | None) -> list[tuple[str, list[str]]]:
    entries: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for entry in COMMON_CJK_FONTS:
        key = str(entry["key"])
        seen.add(key)
        default_paths = entry["paths"]
        override = _override_paths(overrides, key)
        if override is not None:
            entries.append((key, override))
        elif isinstance(default_paths, list):
            entries.append((key, [str(p) for p in default_paths]))
    if overrides:
        for key in overrides:
            if key in seen:
                continue
            extra = _override_paths(overrides, key)
            if extra:
                entries.append((key, extra))
    return entries


def default_font_config() -> dict[str, list[str]]:
    config: dict[str, list[str]] = {}
    for entry in COMMON_CJK_FONTS:
        key = str(entry["key"])
        paths = entry["paths"]
        if not isinstance(paths, list):
            continue
        for raw in paths:
            candidate = Path(str(raw))
            if candidate.is_file():
                config[key] = [str(candidate)]
                break
    return config


def resolve_common_font(key: str, overrides: dict[str, object] | None = None) -> Path | None:
    for entry_key, paths in _merged_font_entries(overrides):
        if entry_key != key:
            continue
        for raw in paths:
            candidate = Path(raw)
            if candidate.is_file():
                return candidate
        return None
    return None


def list_common_fonts(
    overrides: dict[str, object] | None = None,
) -> list[dict[str, str | bool]]:
    items: list[dict[str, str | bool]] = []
    for key, paths in _merged_font_entries(overrides):
        resolved: Path | None = None
        for raw in paths:
            candidate = Path(raw)
            if candidate.is_file():
                resolved = candidate
                break
        if resolved is not None:
            items.append({"key": key, "path": str(resolved), "exists": True})
        else:
            fallback = paths[0] if paths else ""
            items.append({"key": key, "path": fallback, "exists": False})
    return items


def quiet_subset_bytes(font_path: Path, text: str) -> bytes:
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
    return buffer.getvalue()


def _cjk_type0_font(
    writer: PdfWriter, font_path: Path, text: str
) -> tuple[DictionaryObject, dict[str, int], dict[int, float]]:
    cache_key = f"{font_path}|{text}"
    subset_bytes = _cmap_cache.get(cache_key)
    if subset_bytes is None:
        subset_bytes = quiet_subset_bytes(font_path, text)
        _cmap_cache[cache_key] = subset_bytes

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
    descriptor[NameObject("/FontName")] = NameObject("/WmCJK")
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
    descendant[NameObject("/BaseFont")] = NameObject("/WmCJK")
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
    type0[NameObject("/BaseFont")] = NameObject("/WmCJK")
    type0[NameObject("/Encoding")] = NameObject("/Identity-H")
    type0[NameObject("/DescendantFonts")] = ArrayObject([writer._add_object(descendant)])
    return type0, cid_lookup, widths


def _hex_text(text: str, cid_lookup: dict[str, int]) -> str:
    parts: list[str] = []
    for ch in text:
        parts.append(f"{cid_lookup.get(ch, 0):04X}")
    return "".join(parts)


def _ext_gstate(writer: PdfWriter, alpha: float) -> IndirectObject:
    gstate = DictionaryObject()
    gstate[NameObject("/Type")] = NameObject("/ExtGState")
    gstate[NameObject("/ca")] = FloatObject(alpha)
    gstate[NameObject("/CA")] = FloatObject(alpha)
    return writer._add_object(gstate)


def _rotation_matrix(angle: int) -> str:
    radians = math.radians(angle)
    cos = math.cos(radians)
    sin = math.sin(radians)
    return f"{cos:.4f} {sin:.4f} {-sin:.4f} {cos:.4f} 0 0"


def _page_rotation(page: PageObject) -> int:
    rotate = page.get("/Rotate")
    if rotate is None:
        return 0
    try:
        value = float(rotate.get_object())
    except (TypeError, ValueError):
        return 0
    normalized = int(value) % 360
    if normalized < 0:
        normalized += 360
    if normalized not in (0, 90, 180, 270):
        return 0
    return normalized


def _display_matrix(rotation: int, width: float, height: float) -> str:
    if rotation == 90:
        return f"0 1 -1 0 {width:.2f} 0 cm"
    if rotation == 180:
        return f"-1 0 0 -1 {width:.2f} {height:.2f} cm"
    if rotation == 270:
        return f"0 -1 1 0 0 {height:.2f} cm"
    return ""


def _text_show_ops(
    font_name: str,
    size: float,
    text: str,
    color: tuple[float, float, float],
    rotation: int,
    cid_lookup: dict[str, int],
    width_map: dict[int, float],
    *,
    bold: bool = False,
    italic: bool = False,
    underline: bool = False,
) -> str:
    red, green, blue = color
    hex_text = _hex_text(text, cid_lookup)
    width = sum(width_map.get(cid_lookup.get(ch, 0), size) for ch in text) * size / 1000.0
    if width <= 0:
        width = _estimate_text_width(size, text)
    radians = math.radians(rotation)
    cos = math.cos(radians)
    sin = math.sin(radians)
    italic_shear = 0.25 if italic else 0.0
    tm_a = cos
    tm_b = sin
    tm_c = -sin + italic_shear * cos
    tm_d = cos + italic_shear * sin
    origin_x = -width / 2.0
    origin_y = -size * 0.35
    tm_e = tm_a * origin_x + tm_c * origin_y
    tm_f = tm_b * origin_x + tm_d * origin_y
    ops: list[str] = [f"BT /{font_name} {size:.2f} Tf"]
    ops.append(f"{tm_a:.4f} {tm_b:.4f} {tm_c:.4f} {tm_d:.4f} {tm_e:.4f} {tm_f:.4f} Tm")
    if bold:
        ops.append(f"2 Tr {size / 24.0:.3f} w")
    ops.append(f"{red:.3f} {green:.3f} {blue:.3f} rg {red:.3f} {green:.3f} {blue:.3f} RG")
    ops.append(f"<{hex_text}> Tj")
    ops.append("ET")
    if underline:
        thickness = max(size / 18.0, 1.0)
        offset = -size / 8.0
        ops.append(
            f"q {cos:.4f} {sin:.4f} {-sin:.4f} {cos:.4f} {-width / 2.0:.4f} {offset:.4f} cm "
            f"{red:.3f} {green:.3f} {blue:.3f} rg "
            f"0 0 {width:.3f} {thickness:.3f} re f Q"
        )
    return " ".join(ops)


def _estimate_text_width(size: float, text: str) -> float:
    total = 0.0
    for ch in text:
        if ord(ch) < 128:
            total += 0.55
        else:
            total += 1.0
    return total * size


def _position_grid(position: str) -> list[tuple[float, float]]:
    values = [0.1, 0.5, 0.9]
    mapping = {
        "top_left": (0, 0),
        "top_center": (0, 1),
        "top_right": (0, 2),
        "mid_left": (1, 0),
        "mid_center": (1, 1),
        "mid_right": (1, 2),
        "bottom_left": (2, 0),
        "bottom_center": (2, 1),
        "bottom_right": (2, 2),
    }
    if position in mapping:
        row, col = mapping[position]
        return [(values[col], 1 - values[row])]
    return []


def _build_text_stamp(
    writer: PdfWriter,
    width: float,
    height: float,
    *,
    text: str,
    font_path: Path,
    font_size: float,
    color: tuple[float, float, float],
    opacity: float,
    rotation: int,
    position: str,
    bold: bool = False,
    italic: bool = False,
    underline: bool = False,
) -> tuple[bytes, DictionaryObject]:
    font, cid_lookup, width_map = _cjk_type0_font(writer, font_path, text)
    font_ref = writer._add_object(font)
    gs_ref = _ext_gstate(writer, opacity)

    show_op = _text_show_ops(
        "F1",
        font_size,
        text,
        color,
        rotation,
        cid_lookup,
        width_map,
        bold=bold,
        italic=italic,
        underline=underline,
    )

    parts: list[str] = []
    if position == "tile":
        step_x = max(font_size * (len(text) + 2), 40.0)
        step_y = max(font_size * 2.2, 40.0)
        rows = int(height // step_y) + 2
        cols = int(width // step_x) + 2
        for row in range(rows):
            for col in range(cols):
                x = col * step_x
                y = row * step_y
                parts.append(f"q /GS0 gs 1 0 0 1 {x:.2f} {y:.2f} cm {show_op} Q")
    else:
        for fx, fy in _position_grid(position):
            parts.append(f"q /GS0 gs 1 0 0 1 {fx * width:.2f} {fy * height:.2f} cm {show_op} Q")

    content_bytes = ("\n".join(parts)).encode("latin-1")
    resources = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            NameObject("/ExtGState"): DictionaryObject({NameObject("/GS0"): gs_ref}),
        }
    )
    return content_bytes, resources


def _build_image_stamp(
    writer: PdfWriter,
    width: float,
    height: float,
    *,
    image_path: Path,
    opacity: float,
    rotation: int,
    position: str,
) -> tuple[bytes, DictionaryObject]:
    import zlib

    from PIL import Image

    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        img_width, img_height = rgb.size
        raw = rgb.tobytes()

    compressed = zlib.compress(raw)
    image_stream = DecodedStreamObject()
    image_stream.set_data(compressed)
    image_stream[NameObject("/Type")] = NameObject("/XObject")
    image_stream[NameObject("/Subtype")] = NameObject("/Image")
    image_stream[NameObject("/Width")] = NumberObject(img_width)
    image_stream[NameObject("/Height")] = NumberObject(img_height)
    image_stream[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
    image_stream[NameObject("/BitsPerComponent")] = NumberObject(8)
    image_stream[NameObject("/Filter")] = NameObject("/FlateDecode")
    image_ref = writer._add_object(image_stream)

    gs_ref = _ext_gstate(writer, opacity)

    scale = min(width * 0.4 / img_width, height * 0.4 / img_height)
    draw_w = img_width * scale
    draw_h = img_height * scale
    draw_op = f"{draw_w:.2f} 0 0 {draw_h:.2f} 0 0 cm /IM0 Do"

    parts: list[str] = []
    if position == "tile":
        step_x = max(draw_w * 1.4, 40.0)
        step_y = max(draw_h * 1.4, 40.0)
        rows = int(height // step_y) + 2
        cols = int(width // step_x) + 2
        for row in range(rows):
            for col in range(cols):
                parts.append(
                    f"q /GS0 gs 1 0 0 1 {col * step_x:.2f} {row * step_y:.2f} cm "
                    f"{_rotation_matrix(rotation)} cm {draw_op} Q"
                )
    else:
        for fx, fy in _position_grid(position):
            offset_x = fx * width - draw_w / 2
            offset_y = fy * height - draw_h / 2
            parts.append(
                f"q /GS0 gs 1 0 0 1 {offset_x:.2f} {offset_y:.2f} cm "
                f"{_rotation_matrix(rotation)} cm {draw_op} Q"
            )

    content_bytes = ("\n".join(parts)).encode("latin-1")
    resources = DictionaryObject(
        {
            NameObject("/XObject"): DictionaryObject({NameObject("/IM0"): image_ref}),
            NameObject("/ExtGState"): DictionaryObject({NameObject("/GS0"): gs_ref}),
        }
    )
    return content_bytes, resources


def _visible_pages(reader: PdfReader, ranges_text: str) -> list[int]:
    total = len(reader.pages)
    if not ranges_text.strip():
        return list(range(total))
    intervals = parse_ranges(ranges_text)
    indices: list[int] = []
    for start, end in intervals:
        for page_no in range(start, end + 1):
            if page_no > total:
                raise WatermarkError(f"page {page_no} out of range (document has {total} pages)")
            indices.append(page_no - 1)
    seen: dict[int, None] = {}
    for index in indices:
        seen.setdefault(index, None)
    return list(seen)


def _apply_stamp(
    writer: PdfWriter,
    page: PageObject,
    stamp_bytes: bytes,
    stamp_resources: DictionaryObject,
    layer: str,
    page_rotation: int,
    page_width: float,
    page_height: float,
) -> None:
    media = page.mediabox
    stamp_page = writer.add_blank_page(width=float(media.width), height=float(media.height))

    stamp_page[NameObject("/Resources")] = stamp_resources

    display_matrix = _display_matrix(page_rotation, page_width, page_height)
    if display_matrix:
        data = f"q {display_matrix} {stamp_bytes.decode('latin-1')} Q".encode("latin-1")
    else:
        data = stamp_bytes
    stamp_stream = DecodedStreamObject()
    stamp_stream.set_data(data)
    stamp_page[NameObject("/Contents")] = writer._add_object(stamp_stream)

    page.merge_page(stamp_page, over=(layer == "foreground"))
    writer.remove_page(len(writer.pages) - 1)


def apply_watermark(
    source: Path,
    *,
    dest: Path | None,
    ranges_text: str,
    position: str,
    opacity: str,
    rotation: int,
    layer: str,
    text: str = "",
    font_path: Path | None = None,
    font_size: float = 36.0,
    color: tuple[float, float, float] = (0.5, 0.5, 0.5),
    image_path: Path | None = None,
    bold: bool = False,
    italic: bool = False,
    underline: bool = False,
    password: str = "",
) -> Path:
    source = source.expanduser().resolve()
    if not source.is_file():
        raise WatermarkError(f"file not found: {source}")
    if source.suffix.lower() != ".pdf":
        raise WatermarkError(f"not a PDF file: {source}")
    if position not in POSITION_CHOICES:
        raise WatermarkError(f"invalid position: {position}")
    if opacity not in OPACITY_CHOICES:
        raise WatermarkError(f"invalid opacity: {opacity}")
    if rotation not in ROTATION_CHOICES:
        raise WatermarkError(f"invalid rotation: {rotation}")
    if layer not in LAYER_CHOICES:
        raise WatermarkError(f"invalid layer: {layer}")

    is_text = text.strip() != ""
    if not is_text and image_path is None:
        raise WatermarkError("either text or image must be provided")
    if is_text and font_path is None:
        raise WatermarkError("font is required for text watermark")

    try:
        reader = PdfReader(str(source))
    except (PyPdfError, OSError) as exc:
        raise WatermarkError(f"failed to read PDF: {exc}") from exc
    if reader.is_encrypted:
        try:
            if reader.decrypt(password) == 0:
                raise WatermarkError("password required or incorrect for encrypted PDF")
        except PyPdfError as exc:
            raise WatermarkError(f"failed to decrypt PDF: {exc}") from exc
    if len(reader.pages) == 0:
        raise WatermarkError("PDF has no pages")

    alpha = OPACITY_CHOICES[opacity]
    targets = _visible_pages(reader, ranges_text)

    writer = PdfWriter()
    writer.append(reader)

    for index in targets:
        page = writer.pages[index]
        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        page_rotation = _page_rotation(page)
        if page_rotation in (90, 270):
            disp_width, disp_height = height, width
        else:
            disp_width, disp_height = width, height
        if is_text:
            assert font_path is not None
            stamp_bytes, stamp_resources = _build_text_stamp(
                writer,
                disp_width,
                disp_height,
                text=text,
                font_path=font_path,
                font_size=font_size,
                color=color,
                opacity=alpha,
                rotation=rotation,
                position=position,
                bold=bold,
                italic=italic,
                underline=underline,
            )
        else:
            assert image_path is not None
            stamp_bytes, stamp_resources = _build_image_stamp(
                writer,
                disp_width,
                disp_height,
                image_path=image_path,
                opacity=alpha,
                rotation=rotation,
                position=position,
            )
        _apply_stamp(
            writer,
            page,
            stamp_bytes,
            stamp_resources,
            layer,
            page_rotation,
            width,
            height,
        )

    buffer = io.BytesIO()
    writer.write(buffer)
    data = buffer.getvalue()

    target = dest if dest is not None else _default_target(source)
    save_pdf_bytes(target, data)
    return target


def _default_target(source: Path) -> Path:
    directory = source.parent / WATERMARK_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return unique_target(directory, f"{source.stem}{OUTPUT_SUFFIX}{source.suffix}")
