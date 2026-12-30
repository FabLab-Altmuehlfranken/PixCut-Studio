import numpy as np
import pytest
from PIL import Image, ImageDraw
from shapely.geometry import Point, box

from pixcut_studio.geometry.cutline import CutSettings, _polygons, compute_cutline, place
from pixcut_studio.geometry.imaging import BackgroundSettings, content_mask, remove_background
from pixcut_studio.geometry.media import MEDIA
from pixcut_studio.geometry.nest import Nester, NestItem
from pixcut_studio.geometry.plt import PltLimits, encode_plt, validate_plt
from pixcut_studio.geometry import svgsrc
from pixcut_studio.printer.svg_to_plt import _plt_path_commands, points_to_plt

FIX = __import__("pathlib").Path(__file__).parent / "fixtures"
STICKER = MEDIA["sticker_4x7"]


def letters_image():
    """Three separate blobs with gaps, like individual letters."""
    img = Image.new("RGBA", (600, 200), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for x in (20, 220, 420):
        d.rectangle([x, 40, x + 150, 160], fill=(200, 0, 0, 255))
    return img


def mask_points_mm(mask, size_mm):
    ys, xs = np.nonzero(mask)
    sx = size_mm[0] / mask.shape[1]
    sy = size_mm[1] / mask.shape[0]
    return np.column_stack([(xs + 0.5) * sx, (ys + 0.5) * sy])


@pytest.mark.parametrize("settings", [
    CutSettings(),
    CutSettings(merge=False),
    CutSettings(rounding_mm=0, smooth_mm=0),
    CutSettings(offset_mm=3, rounding_mm=8, smooth_mm=6),
])
def test_cutline_keeps_clearance_to_artwork(settings):
    img = remove_background(Image.open(FIX / "meow-sticker.png").convert("RGBA"), BackgroundSettings())
    mask = content_mask(img)
    size = (40.0, 40.0 * img.height / img.width)
    geom = compute_cutline(mask, size, settings)
    assert not geom.is_empty and geom.is_valid
    boundary = geom.boundary
    pts = mask_points_mm(mask, size)[::50]
    # every artwork pixel is inside the cut and at least ~offset away from it
    assert all(geom.contains(Point(p)) for p in pts[::10])
    min_dist = min(boundary.distance(Point(p)) for p in pts)
    assert min_dist >= settings.offset_mm - 0.35


def test_merge_joins_separate_parts_into_one_outline():
    img = letters_image()
    mask = content_mask(img)
    merged = compute_cutline(mask, (60, 20), CutSettings(offset_mm=0.5, merge=True))
    separate = compute_cutline(mask, (60, 20), CutSettings(offset_mm=0.5, merge=False, rounding_mm=0.5, smooth_mm=0))
    assert len(_polygons(merged)) == 1
    assert len(_polygons(separate)) == 3


def test_merge_bridges_parts_too_far_for_closing():
    img = letters_image()
    mask = content_mask(img)
    geom = compute_cutline(mask, (300, 100), CutSettings(offset_mm=1, merge=True, merge_mm=1))
    assert len(_polygons(geom)) == 1


def test_shapes():
    mask = content_mask(letters_image())
    for shape in ("convex", "rounded_rect", "circle", "frame"):
        g = compute_cutline(mask, (60, 20), CutSettings(shape=shape))
        assert len(_polygons(g)) == 1, shape
    assert compute_cutline(mask, (60, 20), CutSettings(shape="none")).is_empty


def test_wand_removes_uniform_background():
    img = Image.new("RGBA", (200, 200), (255, 255, 255, 255))
    ImageDraw.Draw(img).ellipse([50, 50, 150, 150], fill=(10, 120, 200, 255))
    out = remove_background(img, BackgroundSettings())  # auto -> wand from border
    a = np.asarray(out.getchannel("A"))
    assert a[5, 5] == 0 and a[100, 100] == 255


def test_wand_keeps_inner_white_when_contiguous():
    img = Image.new("RGBA", (200, 200), (255, 255, 255, 255))
    d = ImageDraw.Draw(img)
    d.ellipse([30, 30, 170, 170], fill=(0, 0, 0, 255))
    d.ellipse([80, 80, 120, 120], fill=(255, 255, 255, 255))  # white hole inside
    out = remove_background(img, BackgroundSettings(mode="wand"))
    a = np.asarray(out.getchannel("A"))
    assert a[100, 100] == 255  # not connected to the border
    out = remove_background(img, BackgroundSettings(mode="wand", contiguous=False))
    assert np.asarray(out.getchannel("A"))[100, 100] == 0


def test_plt_encoder_matches_reference_tokens():
    # starts at the vertex nearest the cutter origin, as the encoder orders rings
    ring = [(30.0, 30.0), (10.0, 10.0), (30.0, 10.0), (30.0, 30.0)]
    ours = encode_plt([ring], [], STICKER, kp=42)
    plt_pts = [((STICKER.height_mm - y) * 40, x * 40) for x, y in ring]
    ref = points_to_plt([plt_pts], kp=42)
    assert ours == ref


def test_plt_validator_accepts_generated_and_rejects_tampering():
    ring = [(10.0, 10.0), (30.0, 10.0), (30.0, 30.0), (10.0, 10.0)]
    good = encode_plt([ring], [], STICKER, kp=42)
    limits = PltLimits(kp_max=60, edge_margin_mm=1.0)
    rep = validate_plt(good, STICKER, limits)
    assert rep.ok, rep.errors
    assert rep.paths == 1 and abs(rep.cut_length_mm - (20 + 20 + 28.28)) < 0.5
    assert not validate_plt(good.replace("KP42", "KP99"), STICKER, limits).ok
    assert not validate_plt(good.replace("IN VER0.1.0", "IN VER0.1.0 XX1;"), STICKER, limits).ok
    off = encode_plt([[(-5.0, 10.0), (30.0, 10.0), (30.0, 30.0), (-5.0, 10.0)]], [], STICKER, kp=42)
    assert not validate_plt(off, STICKER, limits).ok
    assert not validate_plt(good, MEDIA["photo_4x6"], limits).ok


def test_perf_mode_uses_reference_alternation():
    ring = [(10.0, 10.0), (60.0, 10.0), (60.0, 60.0), (10.0, 10.0)]
    from pixcut_studio.geometry.plt import PerfSettings
    text = encode_plt([ring], [], STICKER, kp=42, perf=PerfSettings(True, 53, 8.0, 0.05))
    assert "KP53" in text and "KP42" in text
    rep = validate_plt(text, STICKER, PltLimits())
    assert rep.ok, rep.errors


def test_nesting_never_overlaps_and_respects_edges():
    circle = Point(0, 0).buffer(12)
    long = box(-30, -6, 30, 6)
    items = [NestItem(f"c{i}", "c", circle) for i in range(8)] + [NestItem(f"l{i}", "l", long) for i in range(4)]
    nester = Nester(101.6, 177.8, edge_mm=3, spacing_mm=2, rotations="90")
    res = nester.run(items, time_budget_s=1.0)
    assert not res.unplaced
    from shapely import affinity
    shapes = []
    for key, (cx, cy, rot) in res.placed.items():
        g = circle if key.startswith("c") else long
        shapes.append(affinity.translate(affinity.rotate(g, rot, origin=(0, 0)), cx, cy))
    safe = box(3, 3, 101.6 - 3, 177.8 - 3)
    for i, a in enumerate(shapes):
        assert safe.contains(a)
        for b in shapes[i + 1:]:
            assert a.distance(b) >= 2.0 - 1e-6


def test_fill_mode_fills_sheet():
    nester = Nester(101.6, 177.8, edge_mm=3, spacing_mm=2, rotations="none")
    res = nester.run([NestItem("c", "c", Point(0, 0).buffer(10))], time_budget_s=0.5, fill=True)
    # 20 mm circles + 2 mm gaps on a ~96 x 172 mm area: 4 x 7 grid at least
    assert len(res.placed) >= 28


def test_svg_cut_layer_detection_and_strip():
    svg = b"""<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="20mm" viewBox="0 0 40 20">
      <rect x="5" y="5" width="30" height="10" fill="#0a0"/>
      <g id="CutContour"><rect x="2" y="2" width="36" height="16" rx="3" fill="none" stroke="#000"/></g>
    </svg>"""
    info = svgsrc.svg_info(svg)
    assert info.physical and info.has_cut and abs(info.width_mm - 40) < 0.01
    cut = svgsrc.svg_cut_geometry(svg)
    assert not cut.kiss.is_empty
    img = svgsrc.render_svg(svg, 400)
    # the cut stroke must not be printed: corner area stays transparent
    assert img.getpixel((25, 100))[3] == 0
    assert img.getpixel((200, 100))[3] == 255


def test_svg_rejects_entities():
    with pytest.raises(ValueError):
        svgsrc.svg_info(b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaa">]><svg xmlns="http://www.w3.org/2000/svg"/>')


def test_place_rotation_is_clockwise_on_screen():
    g = box(0, 0, 10, 2)  # wide bar, image 10x2
    placed = place(g, (10, 2), 50, 50, 90)
    minx, miny, maxx, maxy = placed.bounds
    assert abs((maxx - minx) - 2) < 1e-6 and abs((maxy - miny) - 10) < 1e-6


def test_merge_off_keeps_parts_separate_with_default_settings():
    # Two 10 mm blocks 6 mm apart: with the default border, rounding and
    # smoothing, the per-image merge switch alone must decide.
    m = np.zeros((100, 260), bool)
    m[:, :100] = True
    m[:, 160:] = True
    merged = compute_cutline(m, (26, 10), CutSettings())
    separate = compute_cutline(m, (26, 10), CutSettings(merge=False))
    assert len(_polygons(merged)) == 1
    assert len(_polygons(separate)) == 2


def test_cut_settings_scale_with_sticker_size():
    s = CutSettings(offset_mm=2.0, rounding_mm=4.0, smooth_mm=4.0, merge_mm=6.0)
    half = s.for_width(25, 50)
    assert (half.offset_mm, half.rounding_mm, half.smooth_mm, half.merge_mm) == (1.0, 2.0, 2.0, 3.0)
    double = s.for_width(100, 50)
    assert double.offset_mm == 4.0 and double.rounding_mm == 8.0
    # shrinking thins the border too (the sheet check warns below 0.5 mm)
    assert s.for_width(10, 50).offset_mm == pytest.approx(0.4)
    fixed = CutSettings(scale_with_size=False)
    assert fixed.for_width(10, 50) == fixed


def test_scaled_border_on_a_small_sticker():
    # 2 mm at a 50 mm reference: a 20 mm sticker gets 0.8 mm
    m = np.ones((100, 100), bool)
    s = CutSettings(shape="convex", offset_mm=2.0)
    small = compute_cutline(m, (20, 20), s.for_width(20, 50))
    fixed = compute_cutline(m, (20, 20), s)
    assert small.bounds[0] == pytest.approx(-0.8, abs=0.05)
    assert fixed.bounds[0] == pytest.approx(-2.0, abs=0.05)


def _ring_radii(geom):
    from pixcut_studio.geometry.cutline import rings_of

    p = np.array(rings_of(geom)[0])
    c = np.array(geom.centroid.coords[0])
    mid = (p[:-1] + p[1:]) / 2.0  # chord midpoints show faceting
    return np.hypot(*(p - c).T), np.hypot(*(mid - c).T), p


def test_circle_cutline_is_a_true_circle():
    m = np.zeros((200, 200), bool)
    m[40:160, 40:160] = True
    g = compute_cutline(m, (40, 40), CutSettings(shape="circle", offset_mm=1.0))
    rv, rm, _ = _ring_radii(g)
    assert rv.max() - rv.min() < 0.01  # vertices on one radius
    assert rv.mean() - rm.min() < 0.005  # chords never cut visibly inside the arc


def test_traced_round_outline_has_no_flat_spots():
    # A traced disc follows the pixel grid; the result must still be round,
    # without the long flat runs a staircase leaves near the axes.
    y, x = np.mgrid[:400, :400]
    disc = (x - 199.5) ** 2 + (y - 199.5) ** 2 < 150 ** 2
    g = compute_cutline(disc, (50, 50), CutSettings())
    rv, rm, p = _ring_radii(g)
    d = np.diff(p, axis=0)
    assert np.hypot(*d.T).max() < 1.0  # no long straight runs
    a = np.arctan2(d[:, 1], d[:, 0])
    turn = np.degrees(np.abs((np.diff(np.r_[a, a[:1]]) + np.pi) % (2 * np.pi) - np.pi))
    assert turn.max() < 3.0  # no visible corners
    assert rv.max() - rv.min() < 0.2  # round within +-0.1 mm


def _emblem_over_text():
    # a diamond "emblem" above a line of six letter blocks of uneven depth
    im = Image.new("L", (600, 400), 0)
    d = ImageDraw.Draw(im)
    d.polygon([(300, 20), (400, 120), (300, 220), (200, 120)], fill=255)
    for i in range(6):
        x = 60 + i * 82
        d.rectangle([x, 240, x + 60, 330 + (20 if i % 2 else 0)], fill=255)  # every 2nd has a "descender"
    return np.array(im) > 0


def test_text_line_is_enclosed_and_emblem_keeps_its_shape():
    from pixcut_studio.geometry.cutline import find_text_lines

    m = _emblem_over_text()
    lines = find_text_lines(m)
    assert len(lines) == 1 and not lines[0][:230].any()  # the emblem is not text
    g = compute_cutline(m, (60, 40), CutSettings())
    # one sticker, and no "skirt": beside the emblem's lower half the cut stays
    # close to it instead of filling the wedge down to the text
    assert len(_polygons(g)) == 1
    probe = box(6, 13, 18, 20)  # left of the diamond's lower half, above the text
    assert not g.intersects(probe)


def test_text_blocks_can_be_turned_off():
    m = _emblem_over_text()
    on = compute_cutline(m, (60, 40), CutSettings())
    off = compute_cutline(m, (60, 40), CutSettings(text_blocks=False))
    assert on.area > off.area  # the gaps between letters are filled only with text blocks
