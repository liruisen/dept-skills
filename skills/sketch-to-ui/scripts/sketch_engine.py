"""sketch_engine · 读已解包的 .sketch：token 统计、图层树、预览 HTML、矢量 SVG。

纯模块，入口在 sketch.py。只依赖标准库。打印的坐标相对画板原点。
文件格式的坑见 ../references/pitfalls.md，每一条的处理都能在这个文件里找到对应代码。
"""
import html
import json
import math
import os
from pathlib import Path
from collections import Counter, defaultdict

WEIGHT_BY_SUFFIX = [
    ("Ultralight", 200), ("UltralightItalic", 200), ("Thin", 100), ("Extralight", 200), ("Light", 300),
    ("Regular", 400), ("Medium", 500), ("Semibold", 600), ("Bold", 700), ("Heavy", 800), ("Black", 900),
]
ALIGN = {0: "left", 1: "right", 2: "center", 3: "justify"}
VALIGN = {0: "top", 1: "center", 2: "bottom"}
VECTOR_CLASSES = {"shapePath", "shapeGroup", "oval", "rectangle", "polygon", "star", "triangle"}
ICON_LEAVES = {"shapePath", "shapeGroup", "oval", "polygon", "star", "triangle"}
# 字体栈里不能带引号：预览 HTML 的 style 属性是单引号包的，引号会把属性截断，
# 后面的字号、颜色、字重全部丢失。macOS 上 PingFang 的拉丁字符由系统字体（SF）出面，所以 -apple-system 在前。
FONT_FAMILY_CSS = {
    "PingFangSC": "-apple-system, PingFang SC, sans-serif", "PingFangHK": "-apple-system, PingFang HK, sans-serif",
    "PingFangTC": "-apple-system, PingFang TC, sans-serif",
    "Inter": "Inter, -apple-system, sans-serif", "SFProText": "-apple-system, sans-serif",
    "SFProDisplay": "-apple-system, sans-serif", "Helvetica": "Helvetica, Arial, sans-serif",
    "HelveticaNeue": "Helvetica Neue, Arial, sans-serif", "Arial": "Arial, sans-serif",
    "Roboto": "Roboto, Arial, sans-serif", "SegoeUI": "Segoe UI, Arial, sans-serif",
}


def css_family(family):
    stack = FONT_FAMILY_CSS.get(family)
    if stack is None:
        stack = str(family or "").replace("'", "").replace('"', "")
    return stack or "sans-serif"


def load(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def walk_layers(node):
    yield node
    for child in node.get("layers", []):
        yield from walk_layers(child)


def color_css(color):
    color = color or {}
    red = round(color.get("red", 0) * 255)
    green = round(color.get("green", 0) * 255)
    blue = round(color.get("blue", 0) * 255)
    alpha = color.get("alpha", 1)
    return "#{:02X}{:02X}{:02X}".format(red, green, blue), alpha


def color_text(color):
    hex_color, alpha = color_css(color)
    return hex_color if alpha >= 0.999 else "{} a={:.2f}".format(hex_color, alpha)


def rgba(color, alpha=None):
    color = color or {}
    use_alpha = color.get("alpha", 1) if alpha is None else alpha
    return "rgba({},{},{},{})".format(
        round(color.get("red", 0) * 255), round(color.get("green", 0) * 255),
        round(color.get("blue", 0) * 255), round(use_alpha, 3))


def num(value):
    value = float(value)
    if abs(value - round(value)) < 0.01:
        return str(int(round(value)))
    return "{:.2f}".format(value).rstrip("0").rstrip(".")


def frame_of(node):
    frame = node.get("frame", {})
    return frame.get("x", 0), frame.get("y", 0), frame.get("width", 0), frame.get("height", 0)


def font_of(values):
    font = values.get("MSAttributedStringFontAttribute") or {}
    attributes = font.get("attributes", font)
    name = attributes.get("name", "")
    size = attributes.get("size", 12)
    family, weight = name, 400
    for suffix, candidate in WEIGHT_BY_SUFFIX:
        if name.endswith("-" + suffix):
            family, weight = name[: -(len(suffix) + 1)], candidate
            break
    italic = "Italic" in name or "Oblique" in name
    return family, weight, size, italic


def radius_of(node):
    if node.get("_class") == "rectangle":
        if node.get("fixedRadius"):
            return node["fixedRadius"]
        points = node.get("points", [])
        if not points:
            return 0
        radii = [round(point.get("cornerRadius", 0), 2) for point in points]
        if len(set(radii)) == 1:
            return radii[0]
        return radii
    return 0


def gradient_css(gradient):
    stops = [
        "{} {}%".format(color_css(stop.get("color"))[0], round(stop.get("position", 0) * 100))
        for stop in gradient.get("stops", [])
    ]

    def parse(point):
        try:
            return [float(part) for part in str(point).strip("{} ").split(",")]
        except ValueError:
            return [0.5, 0.0]

    sx, sy = parse(gradient.get("from", "{0.5, 0}"))
    ex, ey = parse(gradient.get("to", "{0.5, 1}"))
    angle = round(math.degrees(math.atan2(ex - sx, -(ey - sy))))
    return "linear-gradient({}deg,{})".format(angle, ",".join(stops))


def style_text(style):
    parts = []
    for fill in style.get("fills", []):
        if not fill.get("isEnabled"):
            continue
        fill_type = fill.get("fillType", 0)
        if fill_type == 0:
            parts.append("fill " + color_text(fill.get("color")))
        elif fill_type == 1:
            parts.append("gradient " + gradient_css(fill.get("gradient", {})))
        else:
            parts.append("fillType {}".format(fill_type))
    for border in style.get("borders", []):
        if not border.get("isEnabled"):
            continue
        dash = border.get("dashPattern") or []
        parts.append("border {}px {}{}".format(
            num(border.get("thickness", 1)), color_text(border.get("color")),
            " dash={}".format(dash) if dash else ""))
    for key, label in (("shadows", "shadow"), ("innerShadows", "innerShadow")):
        for shadow in style.get(key, []):
            if shadow.get("isEnabled"):
                parts.append("{} {} {} blur {} spread {} {}".format(
                    label, num(shadow.get("offsetX", 0)), num(shadow.get("offsetY", 0)),
                    num(shadow.get("blurRadius", 0)), num(shadow.get("spread", 0)), color_text(shadow.get("color"))))
    opacity = style.get("contextSettings", {}).get("opacity", 1)
    if opacity < 0.999:
        parts.append("opacity {}".format(num(opacity)))
    blur = style.get("blur", {})
    if blur.get("isEnabled"):
        parts.append("blur {}".format(num(blur.get("radius", 0))))
    return "; ".join(parts)


def style_css(style, scale):
    rules = []
    backgrounds = []
    for fill in style.get("fills", []):
        if not fill.get("isEnabled"):
            continue
        fill_type = fill.get("fillType", 0)
        if fill_type == 0:
            backgrounds.append(rgba(fill.get("color")))
        elif fill_type == 1:
            backgrounds.append(gradient_css(fill.get("gradient", {})))
        else:
            backgrounds.append("repeating-linear-gradient(45deg,#ddd 0 2px,#fff 2px 4px)")
    if backgrounds:
        rules.append("background:{};".format(backgrounds[0]))
    for border in style.get("borders", []):
        if not border.get("isEnabled"):
            continue
        style_name = "dashed" if border.get("dashPattern") else "solid"
        rules.append("border:{}px {} {};".format(
            num(border.get("thickness", 1) * scale), style_name, rgba(border.get("color"))))
        if border.get("position", 0) in (1, 2):
            rules.append("box-sizing:border-box;")
    shadows = []
    for shadow in style.get("shadows", []):
        if shadow.get("isEnabled"):
            shadows.append("{}px {}px {}px {}px {}".format(
                num(shadow.get("offsetX", 0) * scale), num(shadow.get("offsetY", 0) * scale),
                num(shadow.get("blurRadius", 0) * scale), num(shadow.get("spread", 0) * scale),
                rgba(shadow.get("color"))))
    for shadow in style.get("innerShadows", []):
        if shadow.get("isEnabled"):
            shadows.append("inset {}px {}px {}px {}px {}".format(
                num(shadow.get("offsetX", 0) * scale), num(shadow.get("offsetY", 0) * scale),
                num(shadow.get("blurRadius", 0) * scale), num(shadow.get("spread", 0) * scale),
                rgba(shadow.get("color"))))
    if shadows:
        rules.append("box-shadow:{};".format(", ".join(shadows)))
    opacity = style.get("contextSettings", {}).get("opacity", 1)
    if opacity < 0.999:
        rules.append("opacity:{};".format(num(opacity)))
    return "".join(rules)


def text_runs(node):
    attributed = node.get("attributedString", {})
    string = attributed.get("string", "")
    runs = []
    for attribute in attributed.get("attributes", []):
        location = attribute.get("location", 0)
        length = attribute.get("length", 0)
        values = attribute.get("attributes", {})
        family, weight, size, italic = font_of(values)
        paragraph = values.get("paragraphStyle", {}) or {}
        runs.append({
            "text": string[location:location + length],
            "family": family, "weight": weight, "size": size, "italic": italic,
            "color": values.get("MSAttributedStringColorAttribute"),
            "line_height": paragraph.get("maximumLineHeight"),
            "alignment": paragraph.get("alignment", 0),
            "kerning": values.get("kerning"),
            "valign": values.get("textStyleVerticalAlignmentKey", 0),
        })
    return runs


def merge_runs(runs):
    merged = []
    keys = ("family", "weight", "size", "italic", "color", "line_height", "alignment", "kerning", "valign")
    for run in runs:
        if merged and all(merged[-1][key] == run[key] for key in keys):
            merged[-1]["text"] += run["text"]
        else:
            merged.append(dict(run))
    return merged


def is_icon_group(node):
    leaves = [child for child in walk_layers(node) if child is not node and not child.get("layers")]
    return bool(leaves) and all(leaf.get("_class") in ICON_LEAVES for leaf in leaves)


def path_to_svg(node, dx=0.0, dy=0.0):
    """Curve points are stored normalized (0..1) against the layer frame; scale them back to points.

    dx / dy shift every coordinate so the sub-paths of a boolean group can be joined into one path.
    """
    points = node.get("points", [])
    if not points:
        return ""
    _, _, width, height = frame_of(node)

    def parse(point):
        try:
            px, py = [float(part) for part in str(point).strip("{} ").replace(" ", "").split(",")]
        except (ValueError, AttributeError):
            return [0.0, 0.0]
        return [px * width + dx, py * height + dy]

    commands = []
    closed = node.get("isClosed", True)
    count = len(points)
    first = parse(points[0].get("point"))
    commands.append("M{} {}".format(num(first[0]), num(first[1])))
    for index, point in enumerate(points):
        if index + 1 >= count:
            break
        nxt = points[index + 1]
        end = parse(nxt.get("point"))
        if point.get("hasCurveTo") and nxt.get("hasCurveFrom"):
            c1 = parse(point.get("curveTo"))
            c2 = parse(nxt.get("curveFrom"))
            commands.append("C{} {} {} {} {} {}".format(
                num(c1[0]), num(c1[1]), num(c2[0]), num(c2[1]), num(end[0]), num(end[1])))
        else:
            commands.append("L{} {}".format(num(end[0]), num(end[1])))
    if closed:
        commands.append("Z")
    return " ".join(commands)


def _has_own_paint(node):
    style = node.get("style", {}) or {}
    return (any(fill.get("isEnabled") for fill in style.get("fills", []))
            or any(border.get("isEnabled") for border in style.get("borders", [])))


def _plain_paths(node, dx, dy):
    """Joined sub-path data of a boolean group whose descendants are all plain shape paths, else None."""
    data = []
    stack = [(node, dx, dy)]
    while stack:
        current, ox, oy = stack.pop()
        for child in current.get("layers", []):
            if not child.get("isVisible", True):
                continue
            cls = child.get("_class")
            turned = ((child.get("rotation") or 0) % 360 or child.get("isFlippedHorizontal")
                      or child.get("isFlippedVertical"))
            cx, cy = frame_of(child)[0:2]
            if cls == "shapePath":
                if turned:
                    return None      # 旋转或翻转过的子路径不能直接拼坐标，退回去逐个画
                data.append(path_to_svg(child, ox + cx, oy + cy))
            elif cls == "shapeGroup" and not _has_own_paint(child):
                if turned:
                    return None
                stack.append((child, ox + cx, oy + cy))
            else:
                return None
    return " ".join(data) if data else None


def _paint(style, inherited):
    fill = inherited.get("fill")
    stroke = inherited.get("stroke")
    for candidate in style.get("fills", []):
        if candidate.get("isEnabled") and candidate.get("fillType", 0) == 0:
            fill = color_css(candidate.get("color"))
            break
    for border in style.get("borders", []):
        if border.get("isEnabled"):
            hex_color, alpha = color_css(border.get("color"))
            stroke = (hex_color, alpha, border.get("thickness", 1))
            break
    opacity = style.get("contextSettings", {}).get("opacity", 1)
    return fill, stroke, opacity


def turn(node):
    """图层的旋转角，归一到 (-180, 180]。没有旋转返回 0。"""
    return ((node.get("rotation") or 0) + 180) % 360 - 180


def local_transform(node):
    """把图层自己的旋转和翻转写成 SVG transform，绕图层中心。

    frame 是旋转之前的矩形，rotation 绕矩形中心转、逆时针为正；翻转是在这之上沿中线镜像。
    没有旋转也没有翻转时返回 None。
    """
    rotation = turn(node)
    flip_x = -1 if node.get("isFlippedHorizontal") else 1
    flip_y = -1 if node.get("isFlippedVertical") else 1
    if not rotation and flip_x == 1 and flip_y == 1:
        return None
    _, _, width, height = frame_of(node)
    center = "{},{}".format(num(width / 2), num(height / 2))
    back = "{},{}".format(num(-width / 2), num(-height / 2))
    return "translate({}) scale({},{}) rotate({}) translate({})".format(center, flip_x, flip_y, num(-rotation), back)


def vector_svg(node, offset_x=0.0, offset_y=0.0, inherited=None, reader=None):
    """SVG markup for a vector node (shapePath / oval / rectangle / shapeGroup / symbolInstance).

    Paint lives on boolean shape groups, so children inherit the nearest enabled paint above them.
    带旋转或翻转的图层先按原样画在原点，再用 local_transform 绕中心转过去。
    """
    cls = node.get("_class")
    if not node.get("isVisible", True):
        return ""
    if cls == "symbolInstance":
        if reader is None:
            return ""
        master, scale = reader.resolve(node)
        if not master:
            return ""
        x, y = frame_of(node)[0:2]
        inner = "".join(
            vector_svg(child, 0.0, 0.0, {"fill": None, "stroke": None}, reader)
            for child in master.get("layers", []))
        own = local_transform(node)
        return "<g transform='translate({},{}) {}scale({})'>{}</g>".format(
            num(offset_x + x), num(offset_y + y), own + " " if own else "", num(scale), inner)
    if cls not in VECTOR_CLASSES:
        return ""
    x, y, width, height = frame_of(node)
    style = node.get("style", {}) or {}
    inherited = inherited if inherited is not None else {"fill": None, "stroke": None}
    fill, stroke, opacity = _paint(style, inherited)
    attrs = ""
    attrs += " fill='{}' fill-opacity='{}'".format(fill[0], num(fill[1])) if fill else " fill='none'"
    if stroke:
        attrs += " stroke='{}' stroke-opacity='{}' stroke-width='{}'".format(
            stroke[0], num(stroke[1]), num(stroke[2]))
    else:
        attrs += " stroke='none'"
    if opacity < 0.999:
        attrs += " opacity='{}'".format(num(opacity))
    attrs += " fill-rule='{}'".format("evenodd" if style.get("windingRule") == 1 else "nonzero")
    if local_transform(node):
        plain = {**node, "rotation": 0, "isFlippedHorizontal": False, "isFlippedVertical": False}
        return "<g transform='translate({},{}) {}'>{}</g>".format(
            num(offset_x + x), num(offset_y + y), local_transform(node),
            vector_svg(plain, -x, -y, inherited, reader))
    if cls == "shapePath":
        return "<path d='{}' {}/>".format(path_to_svg(node, offset_x + x, offset_y + y), attrs)
    position = "transform='translate({},{})'".format(num(offset_x + x), num(offset_y + y))
    if cls == "oval":
        return "<ellipse cx='{}' cy='{}' rx='{}' ry='{}'{} {}/>".format(
            num(width / 2), num(height / 2), num(width / 2), num(height / 2), attrs, position)
    if cls == "rectangle":
        radius = radius_of(node)
        rx = num(radius) if isinstance(radius, (int, float)) else 0
        return "<rect x='0' y='0' width='{}' height='{}' rx='{}'{} {}/>".format(
            num(width), num(height), rx, attrs, position)
    data = _plain_paths(node, offset_x + x, offset_y + y)
    if data:
        return "<path d='{}' {}/>".format(data, attrs)
    inner = "".join(
        vector_svg(child, offset_x + x, offset_y + y, {"fill": fill, "stroke": stroke}, reader)
        for child in node.get("layers", []))
    return "<g>{}</g>".format(inner)


class Reader:
    def __init__(self, document):
        self.symbols = {}
        for entry in document.get("foreignSymbols", []) or []:
            master = entry.get("symbol") or entry.get("symbolMaster")
            if master:
                self.symbols[entry.get("symbolID") or master.get("symbolID")] = master

    def register_page(self, page):
        for node in walk_layers(page):
            if node.get("_class") == "symbolMaster":
                self.symbols[node.get("symbolID")] = node

    def resolve(self, node):
        """返回 (母版, 缩放)。实例被拖大拖小时 scale 字段未必跟着变，以实例和母版的宽度比为准。"""
        master = self.symbols.get(node.get("symbolID"))
        if not master:
            return None, 1.0
        width = node.get("frame", {}).get("width") or 0
        master_width = master.get("frame", {}).get("width") or 1
        if width and abs(width - master_width) > 0.01:
            return master, width / master_width
        return master, node.get("scale") or 1.0


def overrides_for(instance):
    mapped = {}
    for override in instance.get("overrideValues", []) or []:
        name = override.get("overrideName", "")
        value = override.get("value")
        if value is None or name == "symbolID":
            continue
        object_id, _, kind = name.rpartition("_")
        if not object_id:
            object_id, kind = name, "string"
        mapped.setdefault(object_id, {})[kind] = value
    return mapped


# ---------------------------------------------------------------- tokens

def run_tokens(out_path, pages):
    colors = defaultdict(lambda: Counter())
    fonts = Counter()
    line_heights = Counter()
    radii = Counter()
    borders = Counter()
    shadows = Counter()
    symbols = Counter()
    text_no_line_height = 0
    for page in pages:
        for node in walk_layers(page):
            cls = node.get("_class")
            if not node.get("isVisible", True):
                continue
            style = node.get("style", {}) or {}
            for fill in style.get("fills", []):
                if fill.get("isEnabled") and fill.get("fillType", 0) == 0:
                    colors[color_text(fill.get("color"))]["fill"] += 1
            for border in style.get("borders", []):
                if border.get("isEnabled"):
                    colors[color_text(border.get("color"))]["border"] += 1
                    borders[num(border.get("thickness", 1))] += 1
            for key in ("shadows", "innerShadows"):
                for shadow in style.get(key, []):
                    if shadow.get("isEnabled"):
                        shadows["{} {} {} blur {} spread {} {}".format(
                            key, num(shadow.get("offsetX", 0)), num(shadow.get("offsetY", 0)),
                            num(shadow.get("blurRadius", 0)), num(shadow.get("spread", 0)),
                            color_text(shadow.get("color")))] += 1
            if cls == "rectangle":
                radius = radius_of(node)
                if radius:
                    radii[str(radius)] += 1
            if cls == "symbolInstance":
                symbols[node.get("name")] += 1
            if cls == "text":
                for run in text_runs(node):
                    fonts["{} {} {}px".format(run["family"], run["weight"], num(run["size"]))] += 1
                    colors[color_text(run["color"])]["text"] += 1
                    if run.get("line_height"):
                        line_heights["{}px / {}px".format(num(run["line_height"]), num(run["size"]))] += 1
                    else:
                        text_no_line_height += 1
    lines = []
    lines.append("== ARTBOARDS ==")
    for page in pages:
        for node in page.get("layers", []):
            if node.get("_class") in ("artboard", "symbolMaster"):
                _, _, width, height = frame_of(node)
                lines.append("  {}x{}  {}".format(num(width), num(height), node.get("name")))
    lines.append("\n== COLORS (times used) ==")
    for color, usage in sorted(colors.items(), key=lambda item: -sum(item[1].values())):
        total = sum(usage.values())
        lines.append("  {:<22} {:>4}  {}".format(color, total, ", ".join("{} {}".format(v, k) for k, v in usage.most_common())))
    lines.append("\n== FONTS family weight size ==")
    for font, count in fonts.most_common():
        lines.append("  {:<34} {}".format(font, count))
    lines.append("\n== LINE HEIGHT (text) ==")
    for item, count in line_heights.most_common():
        lines.append("  {:<20} {}".format(item, count))
    lines.append("  (no explicit line height: {} runs)".format(text_no_line_height))
    lines.append("\n== RECT RADII ==")
    for item, count in radii.most_common():
        lines.append("  {:<20} {}".format(item, count))
    lines.append("\n== BORDER WIDTHS ==")
    for item, count in borders.most_common():
        lines.append("  {:<20} {}".format(item, count))
    lines.append("\n== SHADOWS ==")
    for item, count in shadows.most_common():
        lines.append("  {:<80} {}".format(item, count))
    lines.append("\n== SYMBOL INSTANCES ==")
    for item, count in symbols.most_common():
        lines.append("  {:<50} {}".format(item, count))
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("wrote {}".format(out_path))


# ---------------------------------------------------------------- tree

STYLE_NAMES = {}   # sharedStyleID → 样式名，由 sketch.py 填（见那边的 style_names）
DUPLICATES = set()  # 叠在一起的重复图层的 do_objectID，由 sketch.py 填（见那边的 mark_duplicates）
TEXT_BOX = {0: "auto-w", 1: "fixed-w", 2: "fixed-wh"}   # 0 宽随文字，1 固定宽、到宽换行，2 宽高都固定


def style_id(node):
    value = node.get("sharedStyleID")
    if isinstance(value, dict):
        return str(value.get("_ref", "")).rsplit("/", 1)[-1]
    return value if isinstance(value, str) else None


def visual_box(node):
    """旋转过的图层在父级里的可见包围盒。

    frame 是旋转之前的矩形（x / y 是它的左上角），rotation 绕矩形中心转。
    所以 [x,y 宽x高] 是旋转前的样子，不是看到的位置；要看位置用这个函数的结果。
    """
    x, y, width, height = frame_of(node)
    angle = math.radians((node.get("rotation") or 0) % 360)
    cos, sin = abs(math.cos(angle)), abs(math.sin(angle))
    center_x, center_y = x + width / 2, y + height / 2
    half_w, half_h = (width * cos + height * sin) / 2, (width * sin + height * cos) / 2
    return center_x - half_w, center_y - half_h, half_w * 2, half_h * 2


def tree_lines(node, offset_x, offset_y, depth, lines, parent_scale=1.0, reader=None):
    cls = node.get("_class")
    if not node.get("isVisible", True):
        return
    if node.get("do_objectID") in DUPLICATES:
        # 和同级里更早的一个图层签名完全相同、位置也相同。稿子上只看得到一份，这里不再展开。
        lines.append("{}<{}> {} DUPLICATE（和同级上一个同名的图层完全重复，叠在一起）".format(
            "  " * depth, cls, node.get("name")))
        return
    x, y, width, height = frame_of(node)
    ax, ay = offset_x + x * parent_scale, offset_y + y * parent_scale
    aw, ah = width * parent_scale, height * parent_scale
    indent = "  " * depth
    position = "[{},{} {}x{}]".format(num(ax), num(ay), num(aw), num(ah))
    rotation = turn(node)
    # 矩形和椭圆翻过来还是它自己（四个角圆角不一样的矩形除外），这种翻转不标，免得满屏 flip
    flipped = (node.get("isFlippedHorizontal") or node.get("isFlippedVertical")) and (
        cls not in ("rectangle", "oval") or isinstance(radius_of(node), list))
    rot = ""
    if rotation or flipped:
        # 方括号里给的是旋转之后的可见位置；旋转前的矩形写在 frame= 里
        bx, by, bw, bh = visual_box(node)
        position = "[{},{} {}x{}]".format(
            num(offset_x + bx * parent_scale), num(offset_y + by * parent_scale), num(bw * parent_scale), num(bh * parent_scale))
        marks = []
        if rotation:
            marks.append("rot={}".format(num(rotation)))
        if flipped:
            marks.append("flip={}{}".format("H" if node.get("isFlippedHorizontal") else "", "V" if node.get("isFlippedVertical") else ""))
        marks.append("frame=[{},{} {}x{}]".format(num(ax), num(ay), num(aw), num(ah)))
        rot = " ".join(marks)
    if cls == "artboard":
        lines.append("")
        lines.append("#" * 110)
        lines.append("# ARTBOARD {}  {}x{}".format(node.get("name"), num(aw), num(ah)))
        lines.append("#" * 110)
        for child in node.get("layers", []):
            tree_lines(child, 0, 0, 0, lines, reader=reader)
        return
    if cls == "symbolMaster":
        lines.append("")
        lines.append("# SYMBOL MASTER {} [{}x{}] {}".format(node.get("name"), num(width), num(height), style_text(node.get("style", {}))))
        for child in node.get("layers", []):
            tree_lines(child, 0, 0, 0, lines, reader=reader)
        return
    sid = style_id(node)
    style = "style={}".format(STYLE_NAMES[sid]) if sid in STYLE_NAMES else ""
    parts = [position]
    if node.get("hasClippingMask"):
        parts.append("MASK")      # 蒙版：自己不显示，只裁同级里排在它后面的图层
    if cls == "symbolInstance":
        _, scale = reader.resolve(node) if reader else (None, parent_scale)
        parts += ["scale={}".format(num(scale)), rot, style]
        lines.append("{}<symbol> {} {}".format(indent, node.get("name"), " ".join(part for part in parts if part)))
        return
    if cls == "bitmap":
        parts += [rot, style]
        ref = (node.get("image") or {}).get("_ref")
        if ref:
            parts.append(str(ref))
        lines.append("{}<bitmap> {} {}".format(indent, node.get("name"), " ".join(part for part in parts if part)))
        return
    if cls == "text":
        runs = merge_runs(text_runs(node))
        content = node.get("attributedString", {}).get("string", "").replace("\n", "\\n")
        if not runs:
            lines.append("{}<text> {!r} {}".format(indent, content, position))
            return
        first = runs[0]
        parts.append("{}/{}/{}px lh={} {} align={} valign={} box={}".format(
            first["family"], first["weight"], num(first["size"] * parent_scale),
            num(first["line_height"] * parent_scale) if first.get("line_height") else "auto",
            color_text(first["color"]) if first.get("color") else "-",
            ALIGN.get(first.get("alignment", 0), 0), VALIGN.get(first.get("valign", 0), "top"),
            TEXT_BOX.get(node.get("textBehaviour", 0), node.get("textBehaviour", 0))))
        parts += [rot, style]
        lines.append("{}<text> {!r} {}".format(indent, content, " ".join(part for part in parts if part)))
        if len(runs) > 1:
            for run in runs:
                lines.append("{}    run {!r} {}/{}px {}".format(
                    indent, run["text"], run["family"], num(run["size"] * parent_scale),
                    color_text(run["color"]) if run.get("color") else "-"))
        return
    if cls == "slice":
        lines.append("{}<slice> {} {}".format(indent, node.get("name"), position))
        return
    if cls in VECTOR_CLASSES:
        radius = radius_of(node)
        summary = style_text(node.get("style", {}))
        if summary:
            parts.append(summary)
        if radius:
            parts.append("radius={}".format(radius))
        parts += [rot, style]
        lines.append("{}<{}> {} {}".format(indent, cls, node.get("name"), " ".join(part for part in parts if part)))
        return
    if cls == "group" and is_icon_group(node):
        summary = style_text(node.get("style", {}))
        if summary:
            parts.append(summary)
        parts += [rot, style]
        lines.append("{}<icon> {} {}".format(indent, node.get("name"), " ".join(part for part in parts if part)))
        return
    summary = style_text(node.get("style", {}))
    if summary:
        parts.append(summary)
    parts += [rot, style]
    lines.append("{}<{}> {} {}".format(indent, cls, node.get("name"), " ".join(part for part in parts if part)))
    for child in node.get("layers", []):
        tree_lines(child, ax, ay, depth + 1, lines, parent_scale, reader)


def run_tree(out_path, pages, reader=None):
    lines = []
    for page in pages:
        lines.append("=" * 110)
        lines.append("PAGE: {}".format(page.get("name")))
        lines.append("=" * 110)
        for node in page.get("layers", []):
            tree_lines(node, 0, 0, 0, lines, reader=reader)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return len(lines)


# ---------------------------------------------------------------- html

def children_html(reader, node, scale, overrides, extract_root, depth):
    """渲染子图层。

    蒙版（hasClippingMask）在 Sketch 里自己不显示，只裁同一容器里排在它后面的图层，直到下一个蒙版为止。
    这里按包围盒近似裁剪，蒙版本体不画。
    """
    parts = []
    mask = None
    for child in node.get("layers", []):
        if child.get("hasClippingMask"):
            mask = child
            continue
        piece = html_node(reader, child, scale, overrides, extract_root, depth + 1)
        if mask is None:
            parts.append(piece)
            continue
        mx, my, mw, mh = frame_of(mask)
        radius = radius_of(mask) if mask.get("_class") == "rectangle" else 0
        if isinstance(radius, list):
            round_css = "border-radius:{};".format(" ".join("{}px".format(num(r * scale)) for r in radius))
        else:
            round_css = "border-radius:{}px;".format(num(radius * scale)) if radius else ""
        window = "position:absolute;left:{}px;top:{}px;width:{}px;height:{}px;overflow:hidden;{}".format(
            num(mx * scale), num(my * scale), num(mw * scale), num(mh * scale), round_css)
        shift = "position:absolute;left:{}px;top:{}px;".format(num(-mx * scale), num(-my * scale))
        parts.append("<div style='{}'><div style='{}'>{}</div></div>".format(window, shift, piece))
    return "".join(parts)


def html_node(reader, node, scale, overrides, extract_root, depth=0):
    cls = node.get("_class")
    if not node.get("isVisible", True) or depth > 60:
        return ""
    x, y, width, height = frame_of(node)
    style = node.get("style", {}) or {}
    override = overrides.get(node.get("do_objectID"), {})
    if override.get("isEnabled") is False:
        return ""
    box = "position:absolute;left:{}px;top:{}px;width:{}px;height:{}px;".format(
        num(x * scale), num(y * scale), num(width * scale), num(height * scale))
    # frame 是旋转之前的矩形：rotation 绕矩形中心转（逆时针为正），翻转沿中线镜像。都交给浏览器绕中心做。
    pieces = []
    if node.get("isFlippedHorizontal"):
        pieces.append("scaleX(-1)")
    if node.get("isFlippedVertical"):
        pieces.append("scaleY(-1)")
    if turn(node):
        pieces.append("rotate({}deg)".format(num(-turn(node))))
    transform = "transform:{};transform-origin:50% 50%;".format(" ".join(pieces)) if pieces else ""
    if cls == "symbolInstance":
        master, symbol_scale = reader.resolve(node)
        inner = ""
        if master:
            inner = children_html(reader, node, symbol_scale, overrides_for(node), extract_root, depth)
        else:
            inner = "<div style='position:absolute;inset:0;background:repeating-linear-gradient(45deg,#f0f 0 4px,#fff 4px 8px)'></div>"
        return "<div style='{}{}'>{}</div>".format(box, transform, inner)
    if cls == "bitmap":
        ref = (node.get("image") or {}).get("_ref")
        if not ref:
            return ""
        url = Path(os.path.abspath(os.path.join(extract_root, ref))).as_uri()
        return "<img src='{}' style='{}{}object-fit:contain;'/>".format(url, box, transform)
    if cls == "text":
        runs = text_runs(node)
        if not runs:
            return ""
        content = override.get("string", node.get("attributedString", {}).get("string", ""))
        first = runs[0]
        size = first["size"] * scale
        if first.get("line_height"):
            line_height = first["line_height"] * scale
        else:
            # 没写行高：用字体的自然行高，文本框的高度就是它的整数倍
            # （PingFang 12px→17、14px→20、16px→22，四份稿子上都成立）。按框高反推行数和行高，
            # 不能看字符串里有没有换行符：内容比框宽时会自动折行。
            natural = size * 1.4
            lines = max(1, int(round(height * scale / natural)))
            line_height = height * scale / lines
        behaviour = node.get("textBehaviour", 0)
        justify = {"center": "center", "bottom": "flex-end"}.get(VALIGN.get(first.get("valign", 0), "top"), "flex-start")
        box_style = [
            "left:{}px".format(num(x * scale)), "top:{}px".format(num(y * scale)),
            "font-family:{}".format(css_family(first["family"])),
            "font-size:{}px".format(num(size)), "line-height:{}px".format(num(line_height)),
            "color:{}".format(rgba(first["color"])), "font-weight:{}".format(first["weight"]),
            "text-align:{}".format(ALIGN.get(first.get("alignment", 0), "left")),
            "white-space:pre-wrap", "word-break:break-word",
            "display:flex", "flex-direction:column", "justify-content:{}".format(justify),
        ]
        if first["italic"]:
            box_style.append("font-style:italic")
        if behaviour == 2:
            box_style += ["width:{}px".format(num(width * scale)), "height:{}px".format(num(height * scale)), "overflow:hidden"]
        elif behaviour == 1:
            box_style += ["width:{}px".format(num(width * scale))]
        else:
            box_style += ["width:max-content", "white-space:pre-wrap"]
        spans = ""
        merged = merge_runs(runs)
        if len(merged) == 1:
            spans = html.escape(content)
        else:
            location = 0
            for run in runs:
                piece = content[location:location + len(run["text"])]
                location += len(run["text"])
                piece_style = []
                if run.get("color"):
                    piece_style.append("color:{}".format(rgba(run["color"])))
                if run["size"] != first["size"]:
                    piece_style.append("font-size:{}px".format(num(run["size"] * scale)))
                if run["weight"] != first["weight"]:
                    piece_style.append("font-weight:{}".format(run["weight"]))
                spans += "<span style='{}'>{}</span>".format(";".join(piece_style), html.escape(piece))
        return "<div style='position:absolute;{}{}'>{}</div>".format(";".join(box_style), transform, spans)
    if cls in VECTOR_CLASSES:
        css = style_css(style, scale)
        radius = radius_of(node)
        if cls == "oval":
            css += "border-radius:50%;"
        elif isinstance(radius, list):
            css += "border-radius:{};".format(" ".join("{}px".format(num(r * scale)) for r in radius))
        elif radius:
            css += "border-radius:{}px;".format(num(radius * scale))
        if cls == "shapeGroup" or cls == "shapePath":
            svg = ("<svg viewBox='0 0 {w} {h}' preserveAspectRatio='none' "
                   "style='position:absolute;left:0;top:0;width:100%;height:100%;overflow:visible'>{body}</svg>").format(
                w=num(width), h=num(height), body=vector_svg(node, 0.0, 0.0, None, reader))
            return "<div style='{}{}'>{}</div>".format(box, transform, svg)
        if cls == "rectangle":
            return "<div style='{}{}{}'></div>".format(box, css, transform)
        inner = children_html(reader, node, 1.0, {}, extract_root, depth)
        return "<div style='{}{}{}'>{}</div>".format(box, css, transform, inner)
    if cls == "slice":
        return ""
    css = "" if cls in ("artboard", "symbolMaster", "group") else style_css(style, scale)
    inner = children_html(reader, node, scale, overrides, extract_root, depth)
    if cls in ("artboard", "symbolMaster"):
        return inner
    return "<div style='{}{}{}'>{}</div>".format(box, css, transform, inner)


def run_html(reader, out_dir, extract_root, pages):
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for page in pages:
        for artboard in page.get("layers", []):
            if artboard.get("_class") not in ("artboard", "symbolMaster"):
                continue
            _, _, width, height = frame_of(artboard)
            name = artboard.get("name", "artboard")
            safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name).strip("_") or "artboard"
            body = html_node(reader, artboard, 1.0, {}, extract_root)
            doc = (
                "<!DOCTYPE html><html><head><meta charset='utf-8'><style>html,body{margin:0;padding:0;background:#fff;}"
                "*{box-sizing:border-box;}</style></head><body><div style='position:relative;width:" + num(width) + "px;height:"
                + num(height) + "px;overflow:hidden;background:#fff;font-family:-apple-system, PingFang SC, Inter, Arial, sans-serif;"
                "-webkit-font-smoothing:antialiased;'>" + body + "</div></body></html>"
            )
            out_path = os.path.join(out_dir, safe_name + ".html")
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write(doc)
            written.append({"html": out_path, "width": int(round(width)), "height": int(round(height)), "name": name})
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(written, fh, ensure_ascii=False, indent=1)
    print("wrote {} pages".format(len(written)))
    for item in written:
        print("  {}x{}  {}".format(item["width"], item["height"], item["name"]))

