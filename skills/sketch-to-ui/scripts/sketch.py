#!/usr/bin/env python3
"""sketch.py · 把 .sketch 解成能读的事实。认组件、下判断归调用方。

用法（一律带 -I 跑）：
  python3 -I sketch.py <file.sketch> [all] [--artboard 子串]... [--work 空目录] [--scale 2]
  python3 -I sketch.py <file.sketch> stats
  python3 -I sketch.py <file.sketch> tokens
  python3 -I sketch.py <file.sketch> tree [--artboard 子串]...
  python3 -I sketch.py <file.sketch> render [--artboard 子串]... [--scale 2]
  python3 -I sketch.py <file.sketch> icons
  python3 -I sketch.py <file.sketch> diff-theme <theme.json>

只依赖标准库。截图要本机有 Chrome / Edge / Chromium，没有就只出 HTML。
产出默认放系统临时目录的 sketch-to-ui-*/out/，命令会打印路径；要留档用 --work 指定一个空目录。

为什么带 -I：稿子是别人给的文件，解包出来是 JSON 和图片。隔离模式下 Python 不从当前目录和脚本目录加载模块，
稿子里就算夹带一个同名 .py 也不会被执行。
"""
import argparse
import collections
import contextlib
import glob
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sketch_engine as engine  # noqa: E402

RENDER_LIMIT = 40      # 选中的画板超过这个数、又没有逐个点名时，不渲染
ICON_MAX = 64          # 图标候选的最大边长
ICON_NAME = re.compile(r"icon|图标", re.I)
FLAT_HIT = 2           # 按白底折算后，色差不超过这个数算命中
NEAR = 14              # 色差不超过这个数算近似（多半是设计师取色手抖）


def say(message=""):
    print(message, flush=True)


# ---------------------------------------------------------------- 解包

def identity_of(path):
    stat = os.stat(path)
    return {"path": path, "size": stat.st_size, "mtime": int(stat.st_mtime)}


def safe_extract(path, dest):
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            name = member.filename.replace("\\", "/")
            parts = [part for part in name.split("/") if part not in ("", ".")]
            if name.startswith("/") or ".." in parts or re.match(r"^[A-Za-z]:", name):
                sys.exit("压缩包里有越界路径，已停止解包：" + member.filename)
        archive.extractall(dest)


def prepare(args):
    """解包到独立目录，返回 (work, extract, out)。

    work 目录里记着来源文件：换一份稿子必须换目录，免得两份稿子的解包内容混在一起。
    """
    source = os.path.abspath(args.file)
    identity = identity_of(source)
    work = os.path.abspath(args.work) if args.work else tempfile.mkdtemp(prefix="sketch-to-ui-")
    marker = os.path.join(work, "source.json")
    if os.path.exists(marker):
        with open(marker, encoding="utf-8") as fh:
            if json.load(fh) != identity:
                sys.exit("work 目录属于另一份稿子，换一个 --work：" + work)
    else:
        if os.path.exists(work) and os.listdir(work):
            sys.exit("work 目录不是空的。解包内容要放独立空目录，换一个 --work：" + work)
        os.makedirs(work, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            json.dump(identity, fh, ensure_ascii=False)
    extract = os.path.join(work, "extract")
    if not os.path.exists(os.path.join(extract, "document.json")):
        say("解包 → " + extract)
        safe_extract(source, extract)
    out = os.path.join(work, "out")
    os.makedirs(out, exist_ok=True)
    return work, extract, out


class Document:
    def __init__(self, extract, source):
        self.extract = extract
        self.source = source
        self.document = engine.load(os.path.join(extract, "document.json"))
        self.meta = {}
        if os.path.exists(os.path.join(extract, "meta.json")):
            self.meta = engine.load(os.path.join(extract, "meta.json"))
        self.pages = [engine.load(p) for p in sorted(glob.glob(os.path.join(extract, "pages", "*.json")))]
        self.reader = engine.Reader(self.document)
        for page in self.pages:
            self.reader.register_page(page)
        engine.STYLE_NAMES = style_names(self.document)

    def boards(self, keywords=()):
        """[(页, 画板或符号母版)]，按名字子串筛。没有关键词就全要。"""
        found = []
        for page in self.pages:
            for node in page.get("layers", []):
                if node.get("_class") in ("artboard", "symbolMaster"):
                    found.append((page, node))
        if keywords:
            lowered = [k.lower() for k in keywords]
            found = [(page, node) for page, node in found
                     if any(k in (node.get("name") or "").lower() for k in lowered)]
        return found

    def page_copies(self, selected):
        """只含选中画板的页面浅拷贝。图层字典本身不复制，所以不占内存。"""
        chosen = collections.defaultdict(list)
        for page, node in selected:
            chosen[id(page)].append(node)
        return [{**page, "layers": chosen[id(page)]} for page in self.pages if chosen[id(page)]]


def select_or_exit(doc, keywords):
    selected = doc.boards(keywords)
    if not selected:
        names = "、".join(node.get("name") or "" for _, node in doc.boards())
        sys.exit("没有名字包含 {} 的画板。现有画板：{}".format(" / ".join(keywords), names))
    missed = [keyword for keyword in keywords
              if not any(keyword.lower() in (node.get("name") or "").lower() for _, node in selected)]
    if missed:
        say("注意：没有名字含「{}」的画板，其余 {} 张照常处理。".format("」「".join(missed), len(selected)))
    return selected


def safe_name(name):
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(name or "")).strip("_")
    return cleaned or "unnamed"


def quiet(call, *positional, **keywords):
    """引擎会往 stdout 打进度，这里收掉，由本脚本统一输出。"""
    with contextlib.redirect_stdout(io.StringIO()):
        return call(*positional, **keywords)


# ---------------------------------------------------------------- 共享样式

def style_names(document):
    """sharedStyleID → 样式名，给图层树当提示用。

    本文件的在 layerStyles / layerTextStyles，外来库的在 foreign* 里的 localSharedStyle。
    名字只留样式名，来源库写在 stats.txt 里，免得图层树每行都拖着一长串。
    """
    return {row[3]: row[1].split("　@")[0] for row in all_styles(document) if row[3]}


def all_styles(document):
    """[(来源, 名字, 样式对象, ID)]。来源写明是本文件的还是哪个外来库的。"""
    rows = []
    for key, kind in (("layerStyles", "图层样式"), ("layerTextStyles", "文本样式")):
        for item in (document.get(key) or {}).get("objects") or []:
            rows.append(("本文件 " + kind, item.get("name") or "", item, item.get("do_objectID")))
    for key, kind in (("foreignLayerStyles", "图层样式"), ("foreignTextStyles", "文本样式")):
        for item in document.get(key) or []:
            local = item.get("localSharedStyle") or {}
            library = item.get("sourceLibraryName") or ""
            rows.append(("外来库 " + kind, (local.get("name") or "") + ("　@" + library if library else ""),
                         local, local.get("do_objectID") or item.get("do_objectID")))
    return rows


def style_value(item):
    """把一个共享样式的值写成人能读的一行。"""
    style = item.get("value") if isinstance(item.get("value"), dict) else item
    parts = []
    for fill in style.get("fills") or []:
        if fill.get("isEnabled", True):
            parts.append("填充 " + engine.color_text(fill.get("color")))
    for border in style.get("borders") or []:
        if border.get("isEnabled", True):
            parts.append("描边 {}px {}".format(engine.num(border.get("thickness", 1)), engine.color_text(border.get("color"))))
    encoded = (style.get("textStyle") or style).get("encodedAttributes") or {}
    font = (encoded.get("MSAttributedStringFontAttribute") or {}).get("attributes") or {}
    if font:
        parts.append("{} {}px".format(font.get("name"), engine.num(font.get("size", 0))))
    if isinstance(encoded.get("MSAttributedStringColorAttribute"), dict):
        parts.append("文字色 " + engine.color_text(encoded["MSAttributedStringColorAttribute"]))
    return "；".join(parts) or "（空样式）"


def style_usage(doc):
    usage = collections.Counter()
    for page in doc.pages:
        for node in engine.walk_layers(page):
            identifier = engine.style_id(node)
            if identifier:
                usage[identifier] += 1
    return usage


def style_lookup(document):
    return {row[3]: (row[0], row[1], style_value(row[2])) for row in all_styles(document) if row[3]}


# ---------------------------------------------------------------- stats

def command_stats(doc, out, args):
    document = doc.document
    counts = collections.Counter()
    rotated = masked = hidden = 0
    instances = []
    for page in doc.pages:
        for node in engine.walk_layers(page):
            counts[node.get("_class")] += 1
            if node.get("isVisible") is False:
                hidden += 1
            if node.get("rotation"):
                rotated += 1
            if node.get("hasClippingMask"):
                masked += 1
            if node.get("_class") == "symbolInstance" and node.get("isVisible", True):
                _, _, width, height = engine.frame_of(node)
                instances.append((node.get("name") or "", round(width), round(height)))
    swatches = document.get("sharedSwatches") or {}
    swatches = swatches.get("objects") or [] if isinstance(swatches, dict) else swatches
    styles = all_styles(document)
    local = collections.Counter(row[0] for row in styles if row[0].startswith("本文件"))
    foreign = collections.Counter(row[0] for row in styles if row[0].startswith("外来库"))
    libraries = sorted({row[1].split("　@")[-1] for row in styles if "　@" in row[1]})
    usage = style_usage(doc)
    lookup = style_lookup(document)
    boards = doc.boards()
    sizes = collections.Counter("{}x{}".format(engine.num(engine.frame_of(node)[2]), engine.num(engine.frame_of(node)[3]))
                                for _, node in boards if node.get("_class") == "artboard")
    def is_icon(name, width, height):
        return max(width, height) <= ICON_MAX or bool(ICON_NAME.search(name))

    icon_like = [name for name, width, height in instances if is_icon(name, width, height)]

    lines = [
        "文件：{}（{} KB）".format(os.path.basename(doc.source), round(os.path.getsize(doc.source) / 1024)),
        "Sketch 版本：{}　页 {}　画板 {}　符号母版 {}".format(
            doc.meta.get("appVersion", "?"), len(doc.pages), sum(sizes.values()), len(boards) - sum(sizes.values())),
        "",
        "三层体检",
    ]
    if swatches:
        lines.append("  颜色变量：{} 个，颜色可以直接读，不用从画布归纳".format(len(swatches)))
        for swatch in swatches:
            lines.append("    {}  {}".format(swatch.get("name"), engine.color_text(swatch.get("value"))))
    else:
        lines.append("  颜色变量：0　→ 颜色没有直读源，只能从画布归纳（见 tokens.txt 的 COLORS）")
    lines.append("  共享样式：本文件 图层 {} / 文本 {}　外来库 图层 {} / 文本 {}{}".format(
        local["本文件 图层样式"], local["本文件 文本样式"], foreign["外来库 图层样式"], foreign["外来库 文本样式"],
        "（{}）".format("、".join(libraries)) if libraries else ""))
    style_hits = sum(usage[identifier] for identifier in usage if identifier in lookup)
    lines.append("  　被图层引用 {} 处，对得上样式对象的 {} 处".format(sum(usage.values()), style_hits))
    if len(instances) == len(icon_like):
        lines.append("  符号：画布上 {} 个可见实例，{}　→ 稿子基本没符号化，按钮 / 输入框 / 表格要靠形态认".format(
            len(instances), "全是图标" if instances else "一个也没有"))
    else:
        lines.append("  符号：画布上 {} 个可见实例，其中 {} 个不是图标，是现成的组件锚点：".format(
            len(instances), len(instances) - len(icon_like)))
        for name in sorted({name for name, width, height in instances if not is_icon(name, width, height)}):
            lines.append("    " + name)
    lines += ["", "共享样式（用了几次　名字　→　值）"]
    for identifier, count in usage.most_common():
        source, name, value = lookup.get(identifier, ("", "（样式对象已经找不到了）", ""))
        lines.append("  {:<5} {}　[{}]　→　{}".format(count, name, source, value))
    if not usage:
        lines.append("  （没有图层引用共享样式）")
    lines += [
        "",
        "画布规模",
        "  文本 {}　矩形 {}　路径 {}　布尔组 {}　位图 {}　组 {}".format(
            counts["text"], counts["rectangle"], counts["shapePath"], counts["shapeGroup"], counts["bitmap"], counts["group"]),
        "  旋转图层 {}　蒙版 {}　隐藏图层 {}".format(rotated, masked, hidden),
        "画板尺寸 top6：" + " · ".join("{} ×{}".format(size, count) for size, count in sizes.most_common(6)),
    ]
    text = "\n".join(lines) + "\n"
    target = os.path.join(out, "stats.txt")
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(text)
    say(text)
    say("体检 → " + target)


# ---------------------------------------------------------------- tokens

def read_tokens(path):
    """tokens.txt → {段落名: [行]}，段落名是不含 == 的标题。"""
    sections, current = collections.OrderedDict(), None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.startswith("== ") and line.endswith(" =="):
                current = line[3:-3]
                sections[current] = []
            elif current and line.strip():
                sections[current].append(line)
    return sections


def command_tokens(doc, out, args):
    target = os.path.join(out, "tokens.txt")
    quiet(engine.run_tokens, target, doc.pages)
    usage, lookup = style_usage(doc), style_lookup(doc.document)
    with open(target, "a", encoding="utf-8") as fh:
        fh.write("\n== SHARED STYLES (times used · name · value) ==\n")
        for identifier, count in usage.most_common():
            _, name, value = lookup.get(identifier, ("", "（样式对象已经找不到了）", ""))
            fh.write("  {:<5} {}\n         {}\n".format(count, name, value))
    say("token → {}（{} 个颜色）".format(target, len(read_tokens(target).get("COLORS (times used)", []))))


# ---------------------------------------------------------------- tree

def signature(node):
    """图层的内容签名：类型、名字、位置尺寸、旋转翻转、文本内容、子图层签名。签名的图层看起来一模一样。"""
    frame = tuple(round(engine.frame_of(node)[i], 2) for i in range(4))
    parts = [node.get("_class"), str(node.get("name")), frame, node.get("rotation") or 0,
             bool(node.get("isFlippedHorizontal")), bool(node.get("isFlippedVertical")),
             (node.get("attributedString") or {}).get("string") if node.get("_class") == "text" else None,
             node.get("symbolID")]
    for child in node.get("layers") or []:
        parts.append(signature(child))
    return tuple(parts)


def mark_duplicates(pages):
    """找出叠在一起的重复图层：同一父级下、签名完全相同、都可见的，只有第一个是有效的。

    设计师复制图层后忘了删，稿子上看起来只有一份，图层树里却会列好几遍。
    返回 {do_objectID: 重复份数}，只含每组里第二个及以后的。
    """
    duplicates = {}

    def visit(node):
        seen = {}
        for child in node.get("layers") or []:
            if child.get("isVisible", True) and child.get("do_objectID"):
                key = signature(child)
                if key in seen:
                    duplicates[child.get("do_objectID")] = True
                else:
                    seen[key] = child
            visit(child)

    for page in pages:
        visit(page)
    return duplicates


def command_tree(doc, out, args):
    target = os.path.join(out, "tree.txt")
    engine.DUPLICATES = mark_duplicates(doc.pages)
    count = quiet(engine.run_tree, target, doc.pages, doc.reader)
    say("图层树 → {}（{} 行）".format(target, count))
    if len(engine.DUPLICATES) > 1:
        say("　其中 {} 个图层是叠在一起的重复副本，已标 DUPLICATE，数个数时别算它们".format(len(engine.DUPLICATES)))
    if not args.artboard:
        return
    selected = select_or_exit(doc, args.artboard)
    part = os.path.join(out, "tree-part.txt")
    count = quiet(engine.run_tree, part, doc.page_copies(selected), doc.reader)
    say("局部图层树 → {}（{} 行，{} 张：{}）".format(
        part, count, len(selected), "、".join(node.get("name") or "" for _, node in selected)))


# ---------------------------------------------------------------- render

def find_browser(explicit):
    candidates = []

    def add(path):
        if path and path not in candidates:
            candidates.append(path)

    add(explicit)
    add(os.environ.get("SKETCH_UI_BROWSER"))
    for root in ("/Applications", os.path.join(os.path.expanduser("~"), "Applications")):
        for app, binary in (("Google Chrome.app", "Google Chrome"), ("Microsoft Edge.app", "Microsoft Edge"),
                            ("Chromium.app", "Chromium"), ("Brave Browser.app", "Brave Browser"),
                            ("Google Chrome Canary.app", "Google Chrome Canary")):
            add(os.path.join(root, app, "Contents", "MacOS", binary))
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LocalAppData")):
        if not base:
            continue
        add(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
        add(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
        add(os.path.join(base, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"))
        add(os.path.join(base, "Chromium", "Application", "chrome.exe"))
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"):
        add(shutil.which(name))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def shoot(browser, item, target, scale, profile):
    width, height = int(item["width"]), int(item["height"])
    command = [
        browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
        "--force-device-scale-factor={}".format(scale), "--virtual-time-budget=3000", "--user-data-dir=" + profile,
        "--window-size={},{}".format(width, height), "--screenshot=" + target, Path(item["html"]).as_uri(),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    return result.returncode == 0 and os.path.getsize(target) > 0


def command_render(doc, out, args):
    selected = select_or_exit(doc, args.artboard)
    if not args.artboard and len(selected) > RENDER_LIMIT and not args.all_boards:
        say("画板有 {} 张，超过 {} 张不自动渲染。先看 tree.txt，再用 --artboard 点名要渲染的画板；全都要就加 --all-boards。".format(
            len(selected), RENDER_LIMIT))
        return
    html_dir, png_dir = os.path.join(out, "html"), os.path.join(out, "png")
    for folder in (html_dir, png_dir):
        if os.path.isdir(folder):
            shutil.rmtree(folder)
    quiet(engine.run_html, doc.reader, html_dir, doc.extract, doc.page_copies(selected))
    with open(os.path.join(html_dir, "manifest.json"), encoding="utf-8") as fh:
        manifest = json.load(fh)
    for item in manifest:
        item["html"] = os.path.join(html_dir, os.path.basename(item["html"]))
    say("预览 HTML → {}（{} 张）".format(html_dir, len(manifest)))
    browser = find_browser(args.chrome)
    if not browser:
        say("没找到 Chrome / Edge / Chromium，跳过截图。用 --chrome 指定浏览器路径，或装一个。")
        return
    os.makedirs(png_dir, exist_ok=True)
    done = failed = 0
    with tempfile.TemporaryDirectory(prefix="sketch-to-ui-browser-") as profile:
        for item in manifest:
            target = os.path.join(png_dir, Path(item["html"]).stem + ".png")
            try:
                ok = shoot(browser, item, target, args.scale, profile)
            except (subprocess.TimeoutExpired, OSError):
                ok = False
            done, failed = done + ok, failed + (not ok)
            say("  {}  {}x{}  {}".format("ok" if ok else "失败", item["width"], item["height"], os.path.basename(target)))
    say("预览 PNG → {}（{} 张，{} 倍）".format(png_dir, done, args.scale))


# ---------------------------------------------------------------- icons

def command_icons(doc, out, args):
    """稿子里用到的图标全部导成 SVG，同一个形状只出一份，并报出用了几次。"""
    svg_dir = os.path.join(out, "svg")
    if os.path.isdir(svg_dir):
        shutil.rmtree(svg_dir)
    os.makedirs(svg_dir)
    found = {}

    def record(name, source, counted):
        width, height = engine.frame_of(source)[2:]
        body = "".join(engine.vector_svg(child, 0.0, 0.0, None, doc.reader) for child in source.get("layers", []))
        body = body or engine.vector_svg(source, 0.0, 0.0, None, doc.reader)
        if not body:
            return
        key = (hashlib.sha1(body.encode("utf-8")).hexdigest()[:10], round(width, 1), round(height, 1))
        entry = found.setdefault(key, {"name": name, "width": width, "height": height, "body": body, "count": 0})
        entry["count"] += 1 if counted else 0

    def visit(node, covered):
        cls = node.get("_class")
        if not node.get("isVisible", True):
            return
        if cls == "symbolInstance":
            master, _ = doc.reader.resolve(node)
            if master:
                record(node.get("name") or master.get("name"), master, True)
            return
        icon = cls == "symbolMaster" or (not covered and engine.is_icon_group(node))
        if not icon and not covered and cls in ("shapeGroup", "shapePath"):
            icon = 0 < max(engine.frame_of(node)[2:]) <= ICON_MAX
        if icon:
            record(node.get("name"), node, cls != "symbolMaster")
        for child in node.get("layers", []):
            visit(child, covered or icon)

    for page in doc.pages:
        visit(page, False)
    rows, used = [], set()
    for entry in sorted(found.values(), key=lambda e: (-e["count"], e["name"] or "")):
        base = safe_name(entry["name"])
        filename, suffix = base + ".svg", 1
        while filename in used:
            suffix, filename = suffix + 1, "{}-{}.svg".format(base, suffix)
        used.add(filename)
        with open(os.path.join(svg_dir, filename), "w", encoding="utf-8") as fh:
            fh.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">{body}</svg>\n'.format(
                w=engine.num(entry["width"]), h=engine.num(entry["height"]), body=entry["body"]))
        rows.append("  {:<4} {}x{}  {}  →  {}".format(
            entry["count"], engine.num(entry["width"]), engine.num(entry["height"]), entry["name"], filename))
    say("图标 → {}（{} 个不同形状）".format(svg_dir, len(rows)))
    say("\n".join(rows))


# ---------------------------------------------------------------- diff-theme

def parse_color(text):
    """'#1677ff'、'#1677ff a=0.65'、'#1677ff80'、'rgba(0, 0, 0, 0.88)' → (r, g, b, a)。认不出返回 None。"""
    text, alpha = str(text).strip(), 1.0
    match = re.search(r"\ba=([0-9.]+)", text)
    if match:
        alpha, text = float(match.group(1)), text[:match.start()].strip()
    rgb = None
    if text.startswith("#"):
        digits = text[1:]
        if len(digits) == 8:
            alpha, digits = int(digits[6:], 16) / 255, digits[:6]
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) == 6:
            try:
                rgb = [int(digits[i:i + 2], 16) for i in (0, 2, 4)]
            except ValueError:
                return None
    else:
        match = re.match(r"rgba?\(([^)]*)\)", text)
        if match:
            parts = [part.strip() for part in match.group(1).split(",")]
            try:
                rgb = [float(part) for part in parts[:3]]
                alpha = float(parts[3]) if len(parts) > 3 else 1.0
            except ValueError:
                return None
    return (rgb[0], rgb[1], rgb[2], alpha) if rgb else None


def flatten(color):
    """半透明颜色铺在白底上之后的样子。设计师常把 rgba 直接吸成实色，要比这个才对得上。"""
    return tuple(channel * color[3] + 255 * (1 - color[3]) for channel in color[:3])


def distance(first, second):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(first, second)))


def dominant_role(usage):
    """'123 text, 73 fill' → 'text'，按次数最多的那个用途算。"""
    counts = re.findall(r"(\d+)\s+(text|fill|border)", usage)
    return max(counts, key=lambda pair: int(pair[0]))[1] if counts else ""


def affinity(name, role):
    """同一个值在主题里可能对应好几个 token。按稿子里这个值的主要用途，挑更说得通的名字。"""
    lowered = name.lower()
    if role == "text" and "text" in lowered:
        return 0
    if role == "border" and "border" in lowered:
        return 0
    if role == "fill" and any(part in lowered for part in ("bg", "fill", "primary", "success", "warning", "error", "info", "white")):
        return 1
    return 2


def match_color(design, theme_colors, role=""):
    """返回 (结果, 主题名, 说明)。结果取 命中 / 近似 / 未命中。"""
    candidates = []
    for name, value in theme_colors:
        target = parse_color(value)
        if not target:
            continue
        same_rgb = all(abs(x - y) < 0.5 for x, y in zip(design[:3], target[:3]))
        if same_rgb and abs(design[3] - target[3]) < 0.005:
            candidates.append((affinity(name, role), 0, "命中", name, ""))
            continue
        flat = distance(flatten(design), flatten(target))
        if flat <= FLAT_HIT:
            note = "按白底折算，主题里是 {}".format(value) if design[3] >= 0.999 else ""
            candidates.append((affinity(name, role), 1, "命中", name, note))
        elif same_rgb:
            candidates.append((affinity(name, role), 2 + abs(design[3] - target[3]), "命中", name,
                               "同色，透明度 {:.2f} vs {:.2f}".format(design[3], target[3])))
        elif flat <= NEAR:
            candidates.append((affinity(name, role), 3 + flat / 100, "近似", name, "和 {} 差 {:.1f}".format(value, flat)))
    if not candidates:
        return "未命中", "", ""
    candidates.sort(key=lambda item: (item[0], item[1]))
    best = candidates[0]
    names = [item[3] for item in candidates if item[:2] == best[:2]]
    return best[2], " / ".join(names[:3]), best[4]


def matching_names(value, table):
    """在 [(名字, 数值)] 里找和 value 相等的全部名字。可能有别名，比如 fontSizeSM 和 fontSizeIcon 都是 12。"""
    names = []
    for name, target in table:
        try:
            if abs(float(target) - value) < 0.01:
                names.append(name)
        except (TypeError, ValueError):
            continue
    return " / ".join(names[:3])


# 每类值的 token 名前缀。组件级覆盖里的值只和同类的比：圆角 8 和字号 8 是两回事。
TOKEN_PREFIX = {"color": ("color",), "fontSize": ("fontSize",), "borderRadius": ("borderRadius",), "lineWidth": ("lineWidth",)}


def override_hits(overrides, kind, wanted):
    """组件级覆盖里有没有这个值。返回 'Modal.borderRadiusLG、Input.colorTextPlaceholder' 这样的说明，没有就返回空串。

    kind 取 color / fontSize / borderRadius / lineWidth，只看同类的 token。
    """
    hits = []
    for component, values in overrides.items():
        for key, value in (values or {}).items():
            if not str(key).startswith(TOKEN_PREFIX[kind]):
                continue
            try:
                same = parse_color(value) == wanted if kind == "color" else abs(float(value) - wanted) < 0.01
            except (TypeError, ValueError):
                same = False
            if same:
                hits.append("{}.{}".format(component, key))
    return "、".join(hits)


def command_diff_theme(doc, out, args):
    tokens_path = os.path.join(out, "tokens.txt")
    if not os.path.exists(tokens_path):
        command_tokens(doc, out, args)
    with open(args.theme, encoding="utf-8") as fh:
        theme = json.load(fh)
    sections = read_tokens(tokens_path)

    def table(key):
        return sorted((theme.get(key) or {}).items(), key=lambda kv: str(kv[0]).lower())

    colors, font_sizes, line_heights, radii, widths = (
        table("colors"), table("fontSizes"), table("lineHeights"), table("radii"), table("lineWidths"))
    overrides = theme.get("componentOverrides") or {}
    report, attention = [], []

    def judge(found, has_table):
        return "命中" if found else ("未命中" if has_table else "没有可比的值")

    def render(title, columns, rows, counter):
        summary = "、".join("{} {}".format(name, counter[name]) for name in ("命中", "近似", "未命中") if counter[name])
        report.extend(["", "## " + title, "", summary or "没有可比的值", "",
                       "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)] + rows)

    def missing(kind, value):
        """全局 token 里没有时，看看是不是哪个组件单独配了。"""
        hit = override_hits(overrides, kind, value)
        return "仅组件级覆盖：" + hit if hit else "主题里没有"

    report += [
        "# 主题对账 · {}".format(os.path.basename(doc.source)), "",
        "设计稿里的值 ↔ `{}`。命中、近似都按主题值走。未命中的逐个判断：是主题漏登记的就补进 theme.json 重跑，"
        "是稿子新拟的值就进「需要你拍板」。".format(args.theme), "",
    ]

    # 颜色
    rows, counter = [], collections.Counter()
    for line in sections.get("COLORS (times used)", []):
        match = re.match(r"^\s+(#\S+(?: a=[0-9.]+)?)\s+(\d+)\s+(.*)$", line)
        design = parse_color(match.group(1)) if match else None
        if not design:
            continue
        result, name, note = match_color(design, colors, dominant_role(match.group(3)))
        counter[result] += 1
        if result == "未命中":
            note = missing("color", design)
        if result != "命中":
            attention.append("颜色　{}　{}　用了 {} 次　{}".format(result, match.group(1), match.group(2), note))
        rows.append("| `{}` | {} | {} | {} | {}{} |".format(
            match.group(1), match.group(2), match.group(3), name or "—", result, " · " + note if note else ""))
    render("颜色", ["设计值", "次数", "用途", "主题里的对应", "结果"], rows, counter)

    # 字号（按字号合并字族和字重）
    by_size = collections.OrderedDict()
    for line in sections.get("FONTS family weight size", []):
        match = re.match(r"^\s+(\S+)\s+(\d+)\s+([\d.]+)px\s+(\d+)$", line)
        if not match:
            continue
        entry = by_size.setdefault(float(match.group(3)), {"count": 0, "weights": collections.Counter(), "families": collections.Counter()})
        entry["count"] += int(match.group(4))
        entry["weights"][int(match.group(2))] += int(match.group(4))
        entry["families"][match.group(1)] += int(match.group(4))
    rows, counter, families = [], collections.Counter(), collections.Counter()
    for size, entry in sorted(by_size.items(), key=lambda kv: -kv[1]["count"]):
        families.update(entry["families"])
        name = matching_names(size, font_sizes)
        result = judge(name, font_sizes)
        counter[result] += 1
        if result == "未命中":
            attention.append("字号　{}px　用了 {} 次　{}".format(engine.num(size), entry["count"], missing("fontSize", size)))
        rows.append("| {}px | {} | {} / {} | {} | {} |".format(
            engine.num(size), entry["count"], "、".join(f for f, _ in entry["families"].most_common(2)),
            "、".join("{} ×{}".format(w, c) for w, c in entry["weights"].most_common()), name or "—", result))
    render("字号", ["设计值", "次数", "字族 / 字重", "主题里的对应", "结果"], rows, counter)
    report += ["", "稿子用的字族：{}。主题的 fontFamily：{}".format(
        "、".join("{} ×{}".format(f, c) for f, c in families.most_common()), theme.get("fontFamily") or "（没登记）")]

    # 行高（主题里可以写倍数，也可以写像素）
    rows, counter = [], collections.Counter()
    for line in sections.get("LINE HEIGHT (text)", []):
        match = re.match(r"^\s+([\d.]+)px / ([\d.]+)px\s+(\d+)$", line)
        if not match:
            continue
        height, size, count = float(match.group(1)), float(match.group(2)), int(match.group(3))
        names = []
        for label, value in line_heights:
            try:
                value = float(value)
            except (TypeError, ValueError):
                continue
            if abs(value - height / size) <= 0.03 or (value > 5 and abs(value * size - height) <= 0.6):
                names.append(label)
        name = " / ".join(names[:3])
        result = judge(name, line_heights)
        counter[result] += 1
        if result == "未命中":
            attention.append("行高　{}px / {}px　用了 {} 次　主题里没有".format(engine.num(height), engine.num(size), count))
        rows.append("| {}px / {}px（{:.2f}） | {} | {} | {} |".format(
            engine.num(height), engine.num(size), height / size, count, name or "—", result))
    render("行高", ["设计值", "次数", "主题里的对应", "结果"], rows, counter)

    # 圆角、线宽。圆角可能逐角不同（[4, 0, 0, 4]），按出现过的每个数分别记
    for title, section, reference, label, kind in (
            ("圆角（矩形）", "RECT RADII", radii, "圆角", "borderRadius"),
            ("线宽", "BORDER WIDTHS", widths, "线宽", "lineWidth")):
        totals, tiny = collections.Counter(), 0
        for line in sections.get(section, []):
            match = re.match(r"^\s+(\[[^\]]*\]|[\d.]+)\s+(\d+)$", line)
            if not match:
                continue
            for value in set(re.findall(r"[\d.]+", match.group(1))):
                if label == "圆角" and 0 < float(value) < 2:
                    tiny += int(match.group(2))     # 图标内部的小圆角，不算页面级的值
                elif float(value) > 0:
                    totals[float(value)] += int(match.group(2))
        rows, counter = [], collections.Counter()
        for value, count in totals.most_common():
            name = matching_names(value, reference)
            result = judge(name, reference)
            counter[result] += 1
            if result == "未命中":
                attention.append("{}　{}　用了 {} 次　{}".format(label, engine.num(value), count, missing(kind, value)))
            rows.append("| {} | {} | {} | {} |".format(engine.num(value), count, name or "—", result))
        if tiny:
            rows.append("| 小于 2 | {} | — | 不列入（图标内部的圆角） |".format(tiny))
        render(title, ["设计值", "次数", "主题里的对应", "结果"], rows, counter)

    if overrides:
        report += ["", "## 组件级覆盖", "", "这些只对单个组件生效，认组件时对着项目里的封装人工核对：", ""]
        for component, values in overrides.items():
            report.append("- {}：{}".format(component, "，".join("{} = {}".format(k, v) for k, v in values.items())))
    heights = theme.get("controlHeights") or {}
    if heights:
        report += ["", "## 控件高度", "",
                   "稿上按钮、输入框的高度先对这里的档位：对得上就是某个现成尺寸（比如 40 = large），对不上才是差异。", ""]
        for name, value in sorted(heights.items(), key=lambda kv: kv[1]):
            report.append("- {}：{}".format(name, value))
    if theme.get("sources"):
        report += ["", "主题来源：" + "、".join(str(source) for source in theme["sources"])]

    target = os.path.join(out, "theme-diff.md")
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("\n".join(report) + "\n")
    say("主题对账 → " + target)
    say("要看的（近似和未命中）：")
    say("\n".join("　" + line for line in attention) or "　无")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", help=".sketch 文件")
    parser.add_argument("command", nargs="?", default="all",
                        choices=["all", "stats", "tokens", "tree", "render", "icons", "diff-theme"])
    parser.add_argument("theme", nargs="?", help="diff-theme 用的 theme.json")
    parser.add_argument("--artboard", action="append", default=[], help="只处理名字含这个子串的画板，可重复")
    parser.add_argument("--work", help="工作目录。不给就新建一个临时目录；给了必须是空目录")
    parser.add_argument("--scale", type=float, default=1, help="截图倍率，默认 1；小画板看不清用 2")
    parser.add_argument("--chrome", help="浏览器可执行文件路径，默认自动找 Chrome / Edge")
    parser.add_argument("--all-boards", action="store_true", help="画板很多（超过 %d 张）时也全部渲染" % RENDER_LIMIT)
    args = parser.parse_args()
    if not os.path.isfile(args.file):
        sys.exit("找不到文件：" + args.file)
    if args.command == "diff-theme" and not args.theme:
        sys.exit("diff-theme 后面要跟 theme.json 的路径")
    if args.command == "diff-theme" and not os.path.isfile(args.theme):
        sys.exit("找不到主题文件：" + args.theme)
    work, extract, out = prepare(args)
    say("work → " + work)
    doc = Document(extract, os.path.abspath(args.file))
    if args.command in ("all", "stats"):
        command_stats(doc, out, args)
    if args.command in ("all", "tokens"):
        command_tokens(doc, out, args)
    if args.command in ("all", "tree"):
        command_tree(doc, out, args)
    if args.command in ("all", "icons"):
        command_icons(doc, out, args)
    if args.command in ("all", "render"):
        command_render(doc, out, args)
    if args.command == "diff-theme":
        command_diff_theme(doc, out, args)


if __name__ == "__main__":
    main()
