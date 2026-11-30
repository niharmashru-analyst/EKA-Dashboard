#!/usr/bin/env python3
"""Generates static/theme-light.css: a real light theme made by re-colouring the dark design (neutral colours are flipped,
brand/accent colours are kept, accent *text* is darkened for contrast, shadows stay dark). Re-run after changing any dark CSS:
    pip install tinycss2 && python tools/make_light_theme.py
Sources: static/dashboard.css, static/extras.css and every inline <style> block in templates/*.html."""
import colorsys, glob, os, re, sys
import tinycss2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCOPE = 'html[data-theme="light"]'
TEXT_PROPS = {"color", "fill", "stroke", "caret-color", "-webkit-text-fill-color", "text-decoration-color"}
SHADOW_PROPS = {"box-shadow", "text-shadow", "filter", "drop-shadow"}
HEX = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{4}|[0-9a-fA-F]{3})\b")
FUNC = re.compile(r"\b(rgba?|hsla?)\(([^)]*)\)", re.I)
NAMED = re.compile(r"\b(white|black)\b", re.I)
URL = re.compile(r"url\([^)]*\)", re.I)


def parse_hex(h):
    h = h[1:]
    if len(h) in (3, 4): h = "".join(c * 2 for c in h)
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4)); a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return r, g, b, a


def parse_func(name, body):
    parts = [p.strip() for p in re.split(r"[,\s/]+", body.strip()) if p.strip()]
    try:
        if name.lower().startswith("rgb"):
            vals = [float(p[:-1]) * 2.55 if p.endswith("%") else float(p) for p in parts[:3]]
            a = float(parts[3][:-1]) / 100 if len(parts) > 3 and parts[3].endswith("%") else (float(parts[3]) if len(parts) > 3 else 1.0)
            return (*vals, a)
        h = float(parts[0].replace("deg", "")) / 360; s = float(parts[1].rstrip("%")) / 100; l = float(parts[2].rstrip("%")) / 100
        r, g, b = colorsys.hls_to_rgb(h, l, s); a = float(parts[3]) if len(parts) > 3 else 1.0
        return r * 255, g * 255, b * 255, a
    except Exception:
        return None


def fmt(r, g, b, a):
    r, g, b = (max(0, min(255, round(v))) for v in (r, g, b))
    return f"rgb({r},{g},{b})" if a >= 0.999 else f"rgba({r},{g},{b},{round(a, 3)})"


def remap(rgba, prop, accent_bg):
    r, g, b, a = rgba
    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    if prop in SHADOW_PROPS:                                   # dark shadows stay dark (softer); light glows stay as they are
        return fmt(r, g, b, a * 0.45) if l < 0.25 else fmt(r, g, b, a)
    text = prop in TEXT_PROPS
    if s > 0.45 and 0.25 < l < 0.9:                            # brand / accent colour
        if text and l > 0.40: l = 0.40 if h < 0.08 or h > 0.8 or 0.25 < h < 0.7 else 0.34   # darker for readable text on light
        elif text: pass
        r2, g2, b2 = colorsys.hls_to_rgb(h, l, s); return fmt(r2 * 255, g2 * 255, b2 * 255, a)
    if text and l > 0.97 and accent_bg: return fmt(r, g, b, a)  # white label on a coloured button stays white
    l2 = 1 - l
    if not text and l < 0.04: l2 = 0.955
    elif not text and l < 0.15: l2 = 1 - (l - 0.04) * 0.25
    if l2 > 0.985: l2 = 0.985 if not text else l2
    s2 = s * (0.6 if (l < 0.3 or l > 0.7) else 1)
    r2, g2, b2 = colorsys.hls_to_rgb(h, l2, s2)
    return fmt(r2 * 255, g2 * 255, b2 * 255, a)


def map_value(val, prop, accent_bg):
    masks = []
    val = URL.sub(lambda m: masks.append(m.group(0)) or f"\0{len(masks) - 1}\0", val)
    changed = [False]

    def sub_hex(m):
        changed[0] = True; return remap(parse_hex(m.group(0)), prop, accent_bg)

    def sub_func(m):
        p = parse_func(m.group(1), m.group(2))
        if p is None: return m.group(0)
        changed[0] = True; return remap(p, prop, accent_bg)

    def sub_named(m):
        changed[0] = True; return remap((255, 255, 255, 1) if m.group(1).lower() == "white" else (0, 0, 0, 1), prop, accent_bg)
    ALL = re.compile(HEX.pattern + "|" + FUNC.pattern + "|" + NAMED.pattern, re.I)

    def sub_all(m):
        t = m.group(0)
        if t.startswith("#"): return sub_hex(m)
        if t.lower() in ("white", "black"):
            changed[0] = True; return remap((255, 255, 255, 1) if t.lower() == "white" else (0, 0, 0, 1), prop, accent_bg)
        mm = FUNC.match(t); p = parse_func(mm.group(1), mm.group(2))
        if p is None: return t
        changed[0] = True; return remap(p, prop, accent_bg)
    val = ALL.sub(sub_all, val)
    val = re.sub(r"\0(\d+)\0", lambda m: masks[int(m.group(1))], val)
    return val, changed[0]


def split_top(sel):
    out, depth, cur = [], 0, ""
    for ch in sel:
        if ch in "([": depth += 1
        elif ch in ")]": depth -= 1
        if ch == "," and depth == 0: out.append(cur.strip()); cur = ""
        else: cur += ch
    if cur.strip(): out.append(cur.strip())
    return out


def scope_selector(sel):
    sel = sel.strip()
    if sel.startswith(":root"): return SCOPE + sel[5:]
    if re.match(r"^html\b", sel): return SCOPE + sel[4:]
    return f"{SCOPE} {sel}"


def is_accent_bg(decls):
    for d in decls:
        if d.type == "declaration" and d.lower_name in ("background", "background-color"):
            for m in list(HEX.finditer(tinycss2.serialize(d.value))):
                r, g, b, _ = parse_hex(m.group(0)); h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
                if s > 0.45 and 0.2 < l < 0.75: return True
    return False


def convert_rules(rules, out):
    for rule in rules:
        if rule.type == "qualified-rule":
            decls = tinycss2.parse_declaration_list(rule.content, skip_comments=True, skip_whitespace=True)
            accent = is_accent_bg(decls); kept = []
            for d in decls:
                if d.type != "declaration": continue
                v, ch = map_value(tinycss2.serialize(d.value), d.lower_name, accent)
                if not ch: continue
                if d.lower_name in ("color",) and accent and re.fullmatch(r"\s*(#fff(fff)?|white)\s*", tinycss2.serialize(d.value), re.I): continue
                kept.append(f"{d.name}:{v.strip()}{'!important' if d.important else ''}")
            if kept:
                sels = ",".join(scope_selector(s) for s in split_top(tinycss2.serialize(rule.prelude)))
                out.append(f"{sels}{{{';'.join(kept)}}}")
        elif rule.type == "at-rule" and rule.lower_at_keyword in ("media", "supports") and rule.content is not None:
            inner = []; convert_rules(tinycss2.parse_rule_list(rule.content, skip_comments=True, skip_whitespace=True), inner)
            if inner: out.append(f"@{rule.at_keyword} {tinycss2.serialize(rule.prelude).strip()}{{{''.join(inner)}}}")


def main():
    sources = [open(os.path.join(ROOT, "static", n), encoding="utf-8").read() for n in ("dashboard.css", "extras.css")]
    for f in sorted(glob.glob(os.path.join(ROOT, "templates", "*.html"))):
        for blk in re.findall(r"<style[^>]*>(.*?)</style>", open(f, encoding="utf-8").read(), re.S):
            if "{{" not in blk and "{%" not in blk: sources.append(blk)
    out = []
    for css in sources: convert_rules(tinycss2.parse_stylesheet(css, skip_comments=True, skip_whitespace=True), out)
    hand = open(os.path.join(ROOT, "tools", "light_theme_extra.css"), encoding="utf-8").read() if os.path.exists(os.path.join(ROOT, "tools", "light_theme_extra.css")) else ""
    body = "/* GENERATED by tools/make_light_theme.py - do not edit by hand; put manual tweaks in tools/light_theme_extra.css */\n" + "\n".join(out) + "\n" + hand
    open(os.path.join(ROOT, "static", "theme-light.css"), "w", encoding="utf-8").write(body)
    print(f"static/theme-light.css: {len(out)} rules, {len(body) // 1024} KB")


if __name__ == "__main__":
    main()
