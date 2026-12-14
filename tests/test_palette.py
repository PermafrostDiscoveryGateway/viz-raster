from pdgraster.Palette import Palette


def test_palette_rgba_table_len_257_with_explicit_colors():
    pal = Palette(["#000000", "#808080", "#ffffff"], "#00000000")
    assert len(pal.rgba_list) == 257


def test_palette_get_color_shapes():
    pal = Palette(["#000000", "#808080", "#ffffff"], "#00000000")
    c0, c1 = pal.get_color(0.0), pal.get_color(1.0)
    assert len(c0) == 4 and len(c1) == 4 and c0 != c1


def test_named_colormap_can_be_used_repeatedly():
    # colormaps 0.4.0/0.4.1 fail on the second lookup of a name with
    # matplotlib >= 3.9 (matplotlib.cm.get_cmap was removed)
    first = Palette("batlow")
    second = Palette("batlow")
    assert first.get_color(0.5) == second.get_color(0.5)
