#!/usr/bin/python3
# SPDX-License-Identifier: MIT
# Nano Reborn: check frames dumped by the Vulkan WSI layer (VK_LAYER_JNR_wsi, JNR_VKWSI_DUMP).
#
#   jd_ppmcheck.py pattern FRAME.ppm          jnr-vkclear four-quadrant image, pixel-exact
#   jd_ppmcheck.py nonblank FRAME.ppm [FRAME2.ppm]
#        a rendered scene (vkcube): >= 256 distinct colours, the most frequent colour (background) covers 20..98 %
#        of the frame, >= 25 % of the central 40 % x 40 % is not background; with FRAME2: same size and >= 1 % of the
#        pixels differ (the scene moved between the two frames)
#   jd_ppmcheck.py screen SHOT.png W H
#        a screenshot of the session (gnome-screenshot, 8-bit RGB/RGBA PNG) contains the jnr-vkclear W x H window as
#        the compositor composited it: one rectangle with all four quadrants at the right place, <= 2 % of its pixels
#        different (cursor, rounded corners).  A tiling/modifier misinterpretation by the compositor scrambles the
#        quadrants (block-linear GOBs are 16 px x 8 rows), so it cannot pass; a solid wrong colour cannot either.
#        When a modal dialog dims the session (GNOME keyring/polkit prompt: pure colours become (k,0,0) ...), the
#        quadrant geometry is still checked by channel pattern and the result is "dimmed" (exit 3), never ok.
#        When another surface covers part of the window (a dialog, a notification), the window is located from
#        any quadrant whose full extent is visible; the result is "obscured" (exit 4), never ok, only when the
#        differing pixels are foreign colours (no quadrant colour in a wrong place), fill one rectangle, are not one
#        solid colour, and every pixel outside that rectangle is exact (<= 2 %).  A mis-tiled window still fails (1).
#        Nothing of the window visible: "fail reason=no_window_quadrant_visible" (exit 1; the batch decides from
#        the session state whether a modal covered it); quadrant colours without a locatable window rectangle are
#        "fail reason=window_colours_scrambled", never hidden.
#   jd_ppmcheck.py content SHOT.png [TOP]
#        a window screenshot (gnome-screenshot -w) of a document viewer (yelp).  Inside the content area
#        (below TOP px of header bar, default 64, 8 px side/bottom margins) the most frequent colour is the page
#        background; the share of pixels differing from it by more than 32 in any channel is reported.  ok when that
#        share is >= 0.5 % (a blank page: one colour, share ~0).  Tells a painted page from
#        an empty content area independently of AT-SPI.
# Prints one PPMCHECK line; exit 0 when the check holds.
import collections
import struct
import sys
import zlib

Q = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (0x20, 0x40, 0x80)]


def read_ppm(path):
    data = open(path, 'rb').read()
    parts = data.split(maxsplit=4)
    if parts[0] != b'P6' or int(parts[3]) != 255:
        raise SystemExit(f'PPMCHECK file={path} result=fail reason=not_a_P6_255_ppm')
    w, h = int(parts[1]), int(parts[2])
    px = parts[4]
    if len(px) < w * h * 3:
        raise SystemExit(f'PPMCHECK file={path} result=fail reason=short_ppm')
    return w, h, px[:w * h * 3]


def pattern(path):
    w, h, px = read_ppm(path)
    bad = 0
    for y in range(h):
        row = px[y * w * 3:(y + 1) * w * 3]
        for x in range(w):
            if tuple(row[3 * x:3 * x + 3]) != Q[(y >= h // 2) * 2 + (x >= w // 2)]:
                bad += 1
    ok = bad == 0
    print(f'PPMCHECK mode=pattern file={path} size={w}x{h} mismatch={bad} result={"ok" if ok else "fail"}')
    return ok


def nonblank(path, path2=None):
    w, h, px = read_ppm(path)
    pix = [px[i:i + 3] for i in range(0, len(px), 3)]
    cnt = collections.Counter(pix)
    bg, bgn = cnt.most_common(1)[0]
    share = bgn / len(pix)
    center = [pix[y * w + x] for y in range(int(h * .3), int(h * .7)) for x in range(int(w * .3), int(w * .7))]
    cfrac = sum(1 for p in center if p != bg) / max(1, len(center))
    ok = len(cnt) >= 256 and 0.20 <= share <= 0.98 and cfrac >= 0.25
    moved = ''
    if path2:
        w2, h2, px2 = read_ppm(path2)
        diff = sum(1 for i in range(0, min(len(px), len(px2)), 3) if px[i:i + 3] != px2[i:i + 3]) / len(pix)
        ok = ok and (w2, h2) == (w, h) and diff >= 0.01
        moved = f' frame2={path2} differing={diff:.3f}'
    print(f'PPMCHECK mode=nonblank file={path} size={w}x{h} distinct={len(cnt)} background=#{bg.hex()} '
          f'background_share={share:.3f} center_not_background={cfrac:.3f}{moved} result={"ok" if ok else "fail"}')
    return ok


def read_png(path):
    data = open(path, 'rb').read()
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise SystemExit(f'PPMCHECK file={path} result=fail reason=not_a_png')
    pos, idat, hdr = 8, [], None
    while pos < len(data):
        n, typ = struct.unpack('>I4s', data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if typ == b'IHDR':
            hdr = struct.unpack('>IIBBBBB', body)
        elif typ == b'IDAT':
            idat.append(body)
        elif typ == b'IEND':
            break
        pos += 12 + n
    w, h, depth, ctype, _, _, inter = hdr
    if depth != 8 or ctype not in (2, 6) or inter:
        raise SystemExit(f'PPMCHECK file={path} result=fail reason=unsupported_png_depth{depth}_type{ctype}_interlace{inter}')
    bpp = 3 if ctype == 2 else 4
    raw = zlib.decompress(b''.join(idat))
    stride = w * bpp
    prev = bytearray(stride)
    out = bytearray(w * h * 3)
    for y in range(h):
        f = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        if bpp == 3:
            out[y * w * 3:(y + 1) * w * 3] = line
        else:
            o = y * w * 3
            out[o:o + w * 3:3] = line[0::4]
            out[o + 1:o + w * 3:3] = line[1::4]
            out[o + 2:o + w * 3:3] = line[2::4]
        prev = line
    return w, h, bytes(out)


def _klass(p):
    """quadrant class of a pixel by its channel pattern (survives a modal's dimming): 0 red, 1 green, 2 blue,
    3 the (0x20,0x40,0x80) quadrant (b > g > r > 0 scaled), None otherwise"""
    r, g, b = p
    if r >= 8 and g <= 2 and b <= 2:
        return 0
    if g >= 8 and r <= 2 and b <= 2:
        return 1
    if b >= 8 and r <= 2 and g <= 2:
        return 2
    if b > g > r and r >= 1 and b >= 8 and 1.5 <= b / max(1, g) <= 2.6 and 1.4 <= g / max(1, r) <= 3.5:
        return 3
    return None


def _locate(px, sw, sh, run_px, match):
    """first row/column where run_px consecutive pixels satisfy match"""
    for y in range(sh):
        row = px[y * sw * 3:(y + 1) * sw * 3]
        n = 0
        for x in range(sw):
            if match(row[3 * x:3 * x + 3]):
                n += 1
                if n >= run_px:
                    return x - n + 1, y
            else:
                n = 0
    return None


def _quadrant_boxes(px, sw, sh, run_px):
    """per quadrant: bounding box (x0, y0, x1, y1) of its exact colour in horizontal runs >= run_px, or None"""
    boxes = []
    for c in Q:
        pat, box = bytes(c) * run_px, None
        for y in range(sh):
            row = px[y * sw * 3:(y + 1) * sw * 3]
            x = row.find(pat)
            while x >= 0:
                if x % 3:
                    x = row.find(pat, x + 1)
                    continue
                e = x + 3 * run_px
                while row[e:e + 3] == bytes(c):
                    e += 3
                x0, x1 = x // 3, e // 3 - 1
                box = (x0, y, x1, y) if box is None else (min(box[0], x0), box[1], max(box[2], x1), y)
                x = row.find(pat, e)
        boxes.append(box)
    return boxes


def _origin_from_boxes(boxes, ww, wh):
    """window origin from quadrants whose full width (x) / full height (y) is visible; None when undetermined"""
    qw, qh = (ww // 2, ww - ww // 2), (wh // 2, wh - wh // 2)
    xs, ys = [], []
    for q, b in enumerate(boxes):
        if b is None:
            continue
        right, bottom = q % 2, q // 2
        if b[2] - b[0] + 1 == qw[right]:
            xs.append(b[0] - right * qw[0])
        if b[3] - b[1] + 1 == qh[bottom]:
            ys.append(b[1] - bottom * qh[0])
    if not xs or not ys:
        return None
    return collections.Counter(xs).most_common(1)[0][0], collections.Counter(ys).most_common(1)[0][0]


def _compare(px, sw, sh, ox, oy, ww, wh, dimmed):
    """-> (bad, total, wrong_quadrant, foreign pixel list) of the window rectangle at (ox, oy)"""
    bad = total = wrong = 0
    foreign = []
    for y in range(wh):
        for x in range(ww):
            total += 1
            q = (y >= wh // 2) * 2 + (x >= ww // 2)
            sx, sy = ox + x, oy + y
            if not (0 <= sx < sw and 0 <= sy < sh):
                bad += 1
                foreign.append((x, y, None))
                continue
            i = (sy * sw + sx) * 3
            p = tuple(px[i:i + 3])
            if dimmed:
                if _klass(p) != q:
                    bad += 1
                continue
            if p != Q[q]:
                bad += 1
                if p in Q:
                    wrong += 1
                else:
                    foreign.append((x, y, p))
    return bad, total, wrong, foreign


def _occluder(foreign, total, wrong, bad):
    """the obscured verdict: (True, detail) when the differing pixels are one foreign rectangle over an exact window"""
    if not foreign or wrong > total * 0.005:
        return False, f'wrong_quadrant={wrong}'
    x0 = min(f[0] for f in foreign)
    x1 = max(f[0] for f in foreign)
    y0 = min(f[1] for f in foreign)
    y1 = max(f[1] for f in foreign)
    area = (x1 - x0 + 1) * (y1 - y0 + 1)
    fill = len(foreign) / area
    colours = len({f[2] for f in foreign if f[2] is not None})
    outside_bad = bad - len(foreign)   # the bounding box holds every foreign pixel: the rest are wrong-quadrant pixels
    visible = total - area
    d = (f'occluder={x1 - x0 + 1}x{y1 - y0 + 1}+{x0}+{y0} occluder_fill={fill:.3f} occluder_colours={colours} '
         f'visible={visible} visible_mismatch={outside_bad}')
    ok = (len(foreign) >= total * 0.02 and fill >= 0.85 and colours >= 2 and visible >= total * 0.1
          and outside_bad <= visible * 0.02)
    return ok, d


def screen(path, ww, wh):
    """exit 0 ok, 1 fail, 3 dimmed (a modal dialog dims the session: not a verdict on the window),
    4 obscured (another surface covers part of an otherwise exact window: not a verdict either)"""
    sw, sh, px = read_png(path)
    red = bytes(Q[0])
    run_px = max(1, ww // 4)
    cands, dimmed = [], False
    for y in range(sh):
        row = px[y * sw * 3:(y + 1) * sw * 3]
        x = row.find(red * run_px)
        while x >= 0 and x % 3:
            x = row.find(red * run_px, x + 1)
        if x >= 0:
            cands.append((x // 3, y))
            break
    best = None
    if cands:   # the fast path: the red quadrant's first row (exact window: mismatch 0)
        best = (cands[0], _compare(px, sw, sh, cands[0][0], cands[0][1], ww, wh, False))
    if best is None or best[1][0] > best[1][1] * 0.02:
        # the window may be partly covered (the red quadrant's top rows, or all of it): locate it from any
        # quadrant whose full extent is visible
        o = _origin_from_boxes(_quadrant_boxes(px, sw, sh, max(2, min(ww, wh) // 8)), ww, wh)
        if o is not None and o not in cands:
            r = _compare(px, sw, sh, o[0], o[1], ww, wh, False)
            if best is None or r[0] < best[1][0]:
                best = (o, r)
    if best is None:
        # GNOME dims everything behind a modal (keyring/polkit prompt): pure red becomes (k, 0, 0) with k < 255
        o = _locate(px, sw, sh, run_px, lambda p: _klass(p) == 0 and p[0] < 250)
        if o is not None:
            dimmed = True
            best = (o, _compare(px, sw, sh, o[0], o[1], ww, wh, True))
    if best is None:
        # quadrant colours on screen but no window rectangle: a scrambled (mis-tiled) window, never "hidden"
        qs = set(Q)
        seen = sum(1 for p in zip(px[0::3], px[1::3], px[2::3]) if p in qs)
        why = 'window_colours_scrambled' if seen >= ww * wh * 0.05 else 'no_window_quadrant_visible'
        print(f'PPMCHECK mode=screen file={path} screen={sw}x{sh} window={ww}x{wh} quadrant_colour_pixels={seen} '
              f'result=fail reason={why}')
        return 1
    (ox, oy), (bad, total, wrong, foreign) = best
    frac = bad / max(1, total)
    ok = frac <= 0.02
    if dimmed:
        print(f'PPMCHECK mode=screen file={path} screen={sw}x{sh} window={ww}x{wh} origin={ox},{oy} dimmed=yes '
              f'red_level={px[(oy * sw + ox) * 3]} geometry_mismatch={bad} geometry_mismatch_share={frac:.4f} '
              f'geometry={"ok" if ok else "fail"} result=dimmed reason=modal_dims_session')
        return 3
    line = (f'PPMCHECK mode=screen file={path} screen={sw}x{sh} window={ww}x{wh} origin={ox},{oy} mismatch={bad} '
            f'mismatch_share={frac:.4f}')
    if ok:
        print(line + ' result=ok')
        return 0
    occ, detail = _occluder(foreign, total, wrong, bad)
    if occ:
        print(f'{line} wrong_quadrant={wrong} {detail} result=obscured reason=another_surface_covers_the_window')
        return 4
    print(f'{line} wrong_quadrant={wrong} {detail} result=fail')
    return 1


CONTENT_MIN_SHARE = 0.005


def content(path, top=64):
    w, h, px = read_png(path)
    x0, x1, y0, y1 = 8, w - 8, min(top, h), h - 8
    if x1 - x0 < 16 or y1 - y0 < 16:
        print(f'PPMCHECK mode=content file={path} size={w}x{h} result=fail reason=window_too_small')
        return False
    cnt = collections.Counter()
    for y in range(y0, y1):
        row = px[y * w * 3:(y + 1) * w * 3]
        for x in range(x0, x1):
            cnt[row[3 * x:3 * x + 3]] += 1
    bg = cnt.most_common(1)[0][0]
    total = sum(cnt.values())
    off = sum(n for c, n in cnt.items() if max(abs(c[i] - bg[i]) for i in range(3)) > 32)
    share = off / max(1, total)
    ok = share >= CONTENT_MIN_SHARE
    print(f'PPMCHECK mode=content file={path} size={w}x{h} area={x1 - x0}x{y1 - y0}+{x0}+{y0} background=#{bg.hex()} '
          f'distinct={len(cnt)} non_background={share:.4f} result={"ok" if ok else "blank"}')
    return ok


if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == 'content':
        sys.exit(0 if content(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 64) else 1)
    if len(sys.argv) >= 5 and sys.argv[1] == 'screen':
        sys.exit(screen(sys.argv[2], int(sys.argv[3]), int(sys.argv[4])))
    if len(sys.argv) >= 3 and sys.argv[1] == 'pattern':
        sys.exit(0 if pattern(sys.argv[2]) else 1)
    if len(sys.argv) >= 3 and sys.argv[1] == 'nonblank':
        sys.exit(0 if nonblank(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None) else 1)
    print(__doc__ or 'usage: jd_ppmcheck.py pattern|nonblank FILE [FILE2] | screen PNG W H | content PNG [TOP]', file=sys.stderr)
    sys.exit(2)
