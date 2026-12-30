'''Tests for optional transparent GIF output.'''

import io

import pytest

np = pytest.importorskip('numpy')
imageio = pytest.importorskip('imageio')
PIL = pytest.importorskip('PIL')
from PIL import Image

import drawsvg as draw


def _rgba_frames(data):
    im = Image.open(data)
    info = dict(im.info)
    frames = []
    for i in range(im.n_frames):
        im.seek(i)
        frames.append(im.convert('RGBA'))
    return im, info, frames


def _parse_gif_structure(data):
    '''Return the global color table size and per-frame metadata.'''
    assert data[:6] in (b'GIF87a', b'GIF89a'), data[:6]
    packed = data[10]
    gct_size = 2 ** ((packed & 0x07) + 1) if packed & 0x80 else 0
    pos = 13 + 3 * gct_size
    frames = []
    while pos < len(data):
        block = data[pos]
        if block == 0x3B:  # Trailer
            break
        elif block == 0x21:  # Extension
            label = data[pos + 1]
            if label == 0xF9:  # Graphic Control Extension
                assert data[pos + 2] == 4
                gce_packed = data[pos + 3]
                delay = data[pos + 4] | (data[pos + 5] << 8)
                transparency = data[pos + 6] if gce_packed & 0x01 else None
                frames.append({
                    'transparency': transparency,
                    'duration_ms': delay * 10,
                    'disposal': (gce_packed >> 2) & 0x07,
                    'color_table_size': None,
                })
                assert data[pos + 7] == 0
                pos += 8
            else:
                pos += 2
                while data[pos] != 0:
                    pos += 1 + data[pos]
                pos += 1
        elif block == 0x2C:  # Image descriptor
            img_packed = data[pos + 9]
            local = bool(img_packed & 0x80)
            size = 2 ** ((img_packed & 0x07) + 1) if local else gct_size
            pos += 10 + (3 * size if local else 0)
            pos += 1  # LZW minimum code size
            while data[pos] != 0:
                pos += 1 + data[pos]
            pos += 1
            assert frames, 'Image descriptor without Graphic Control Extension'
            frames[-1]['color_table_size'] = size
        else:
            raise AssertionError(f'Unexpected GIF block {block:#x} at {pos}')
    return {
        'gct_size': gct_size,
        'background': data[11],
        'frames': frames,
    }


def _assert_color_tables_cover_transparency(structure):
    assert structure['gct_size'] == 256
    assert structure['background'] == 255
    for frame in structure['frames']:
        assert frame['transparency'] is not None
        assert frame['color_table_size'] == 256
        assert frame['transparency'] < frame['color_table_size']


def test_save_video_transparent_gif_from_array_frames(tmp_path):
    frames = []
    for fill, x0 in [((255, 0, 0, 255), 1), ((0, 200, 0, 255), 4)]:
        frame = np.zeros((8, 8, 4), dtype=np.uint8)
        frame[2:6, x0:x0 + 3] = fill
        frames.append(frame)

    out = tmp_path / 'anim.gif'
    draw.save_video(frames, str(out), duration=0.05, gif_transparency=True)
    data = out.read_bytes()

    im, info, rgba_frames = _rgba_frames(str(out))
    assert im.n_frames == 2
    assert info.get('transparency') == 255
    for frame, fill, x0 in zip(rgba_frames,
                               [(255, 0, 0), (0, 200, 0)], [1, 4]):
        assert frame.size == (8, 8)
        # Background pixels are transparent
        for xy in [(0, 0), (7, 7), (0, 7), (7, 0)]:
            assert frame.getpixel(xy)[3] == 0
        # The opaque block keeps its color
        px = frame.getpixel((x0 + 1, 3))
        assert px[3] == 255
        assert px[:3] == fill
    # The old block location is transparent again in the second frame
    assert rgba_frames[0].getpixel((2, 3))[:3] == (255, 0, 0)
    assert rgba_frames[0].getpixel((2, 3))[3] == 255
    assert rgba_frames[1].getpixel((2, 3))[3] == 0
    assert im.info.get('duration') == 50

    structure = _parse_gif_structure(data)
    _assert_color_tables_cover_transparency(structure)
    assert [f['duration_ms'] for f in structure['frames']] == [50, 50]
    assert [f['disposal'] for f in structure['frames']] == [2, 2]


def test_transparent_gif_color_tables_include_index_255():
    # Only two real colors: adaptive quantization can return a tiny palette
    frame = np.zeros((8, 8, 4), dtype=np.uint8)
    frame[2:6, 2:6] = (255, 0, 0, 255)

    out = io.BytesIO()
    draw.save_video([frame, frame], out, format='gif',
                    gif_transparency=True)
    data = out.getvalue()

    structure = _parse_gif_structure(data)
    _assert_color_tables_cover_transparency(structure)
    assert len(structure['frames']) == 2
    for frame_info in structure['frames']:
        assert frame_info['transparency'] == 255
        # The active palette must have 256 entries, not e.g. 4
        assert frame_info['color_table_size'] == 256


def test_save_video_transparent_gif_to_file_like_object():
    frame = np.zeros((4, 4, 4), dtype=np.uint8)
    frame[:, :] = (10, 20, 30, 0)
    frame[1, :] = (200, 50, 50, 100)
    frame[2:, :] = (0, 200, 0, 255)

    out = io.BytesIO()
    draw.save_video([frame], out, format='gif', gif_transparency=True,
                    gif_alpha_threshold=128)
    out.seek(0)

    im, info, frames = _rgba_frames(out)
    assert im.n_frames == 1
    assert info.get('transparency') == 255
    rgba = frames[0]
    # Fully transparent row
    assert rgba.getpixel((0, 0))[3] == 0
    # Semi-transparent row is below the threshold of 128
    assert rgba.getpixel((0, 1))[3] == 0
    # Opaque row
    assert rgba.getpixel((0, 2)) == (0, 200, 0, 255)


def test_gif_alpha_threshold_only_transparent_below_threshold():
    frame = np.zeros((4, 4, 4), dtype=np.uint8)
    frame[:, :] = (10, 20, 30, 0)
    frame[1, :] = (200, 50, 50, 100)
    frame[2:, :] = (0, 200, 0, 255)

    # No threshold: only alpha == 0 is transparent
    out = io.BytesIO()
    draw.save_video([frame], out, format='gif', gif_transparency=True)
    out.seek(0)
    _, info, frames = _rgba_frames(out)
    assert info.get('transparency') == 255
    rgba = frames[0]
    assert rgba.getpixel((0, 0))[3] == 0
    assert rgba.getpixel((0, 1)) == (200, 50, 50, 255)
    assert rgba.getpixel((0, 2)) == (0, 200, 0, 255)


def test_gif_alpha_threshold_boundary():
    frame = np.zeros((4, 4, 4), dtype=np.uint8)
    frame[0:2, :] = (10, 20, 30, 127)
    frame[2:3, :] = (40, 50, 60, 128)
    frame[3, :] = (0, 200, 0, 255)

    out = io.BytesIO()
    draw.save_video([frame], out, format='gif', gif_transparency=True,
                    gif_alpha_threshold=128)
    out.seek(0)
    _, info, frames = _rgba_frames(out)
    assert info.get('transparency') == 255
    rgba = frames[0]
    # Strict comparison: alpha < 128 is transparent, alpha == 128 is not
    assert rgba.getpixel((0, 0))[3] == 0
    assert rgba.getpixel((0, 1))[3] == 0
    assert rgba.getpixel((0, 2)) == (40, 50, 60, 255)
    assert rgba.getpixel((0, 3)) == (0, 200, 0, 255)


def test_gif_transparency_default_dispatches_to_imageio(monkeypatch):
    from drawsvg import video as video_mod

    calls = []
    real_mimsave = imageio.mimsave

    def spy_mimsave(file, frames, **kwargs):
        calls.append((file, frames, dict(kwargs)))
        return real_mimsave(file, frames, **kwargs)

    def fail_transparent(*args, **kwargs):
        raise AssertionError('Transparent GIF path should not be used')

    monkeypatch.setattr(imageio, 'mimsave', spy_mimsave)
    monkeypatch.setattr(video_mod, '_save_transparent_gif', fail_transparent)

    frame = np.zeros((4, 4, 4), dtype=np.uint8)
    frame[:, :] = (200, 50, 50, 100)
    frame[1:, :] = (0, 200, 0, 255)

    out = io.BytesIO()
    draw.save_video([frame], out, format='gif')
    assert len(calls) == 1
    assert calls[0][0] is out
    assert calls[0][2] == {'format': 'gif'}
    out.seek(0)
    _, _, frames = _rgba_frames(out)
    # Without gif_transparency, the semi-transparent pixel stays opaque
    assert frames[0].getpixel((0, 0))[3] == 255

    # Explicit False also goes to ImageIO and gif_* options are not forwarded
    out2 = io.BytesIO()
    draw.save_video([frame], out2, format='gif', duration=0.1,
                    gif_transparency=False, gif_alpha_threshold=128)
    assert len(calls) == 2
    assert calls[1][2] == {'format': 'gif', 'duration': 0.1}


def test_fully_transparent_frame_between_opaque_frames():
    opaque = np.zeros((8, 8, 4), dtype=np.uint8)
    opaque[:, :] = (0, 0, 0, 255)
    blank = np.zeros((8, 8, 4), dtype=np.uint8)

    out = io.BytesIO()
    draw.save_video([opaque, blank, opaque], out, format='gif',
                    duration=[0.1, 0.25, 0.1], gif_transparency=True)
    data = out.getvalue()

    # Only one GIF header in the whole stream
    assert data[:6] == b'GIF89a'
    assert data.count(b'GIF8') == 1

    structure = _parse_gif_structure(data)
    _assert_color_tables_cover_transparency(structure)
    assert len(structure['frames']) == 3
    assert [f['duration_ms'] for f in structure['frames']] == [100, 250, 100]
    assert all(f['disposal'] == 2 for f in structure['frames'])

    out.seek(0)
    im = Image.open(out)
    assert im.n_frames == 3
    durations = []
    alphas = []
    for i in range(im.n_frames):
        im.seek(i)
        rgba = im.convert('RGBA')
        durations.append(im.info.get('duration'))
        alphas.append(rgba.getpixel((4, 4))[3])
        assert rgba.getpixel((0, 0))[3] == alphas[-1]
    # Blank frame keeps its duration and is transparent; opaque frame returns
    assert durations == [100, 250, 100]
    assert alphas == [255, 0, 255]


def test_transparent_gif_rejects_reserved_pillow_options():
    # All-transparent frame; without the guard, transparency=0 would make
    # the blank frame opaque.  The option must be rejected clearly.
    frame = np.zeros((4, 4, 4), dtype=np.uint8)
    with pytest.raises(ValueError, match='transparency'):
        draw.save_video([frame], io.BytesIO(), format='gif',
                        gif_transparency=True, transparency=0)
    with pytest.raises(ValueError, match='transparency'):
        draw.save_video([frame], io.BytesIO(), format='gif',
                        gif_transparency=True, transparency=255)

    # A caller-supplied short palette must not replace the padded 256-entry
    # palette and the distinct index-255 sentinel colors.
    short_palette = [0, 0, 0, 255, 255, 255]
    with pytest.raises(ValueError, match='palette'):
        draw.save_video([frame], io.BytesIO(), format='gif',
                        gif_transparency=True, palette=short_palette)

    # The background index is reserved for the transparent sentinel.
    with pytest.raises(ValueError, match='background'):
        draw.save_video([frame], io.BytesIO(), format='gif',
                        gif_transparency=True, background=0)


def test_transparent_gif_background_index_is_255():
    opaque = np.zeros((8, 8, 4), dtype=np.uint8)
    opaque[:, :] = (0, 0, 0, 255)
    blank = np.zeros((8, 8, 4), dtype=np.uint8)

    out = io.BytesIO()
    draw.save_video([opaque, blank, opaque], out, format='gif',
                    duration=0.1, gif_transparency=True)
    structure = _parse_gif_structure(out.getvalue())
    assert structure['background'] == 255
    assert structure['gct_size'] == 256
    _assert_color_tables_cover_transparency(structure)


def test_frame_animate_video_transparent_gif_drawing(tmp_path):
    try:
        import cairosvg  # noqa: F401
    except (ImportError, OSError):
        pytest.skip('CairoSVG is not available to rasterize drawings')

    def draw_frame(i):
        d = draw.Drawing(8, 8)
        d.append(draw.Rectangle(1 + i, 1, 3, 3, fill='red'))
        return d

    out = tmp_path / 'anim.gif'
    with draw.frame_animate_video(
            str(out), draw_frame, duration=0.05,
            gif_transparency=True, gif_alpha_threshold=128) as anim:
        for i in range(3):
            anim.draw_frame(i)

    im, info, rgba_frames = _rgba_frames(str(out))
    assert im.n_frames == 3
    assert info.get('transparency') == 255
    for i, rgba in enumerate(rgba_frames):
        assert rgba.getpixel((0, 0))[3] == 0
        assert rgba.getpixel((7, 7))[3] == 0
        px = rgba.getpixel((2 + i, 2))
        assert px[3] == 255
        assert px[:3] == (255, 0, 0)
    assert im.info.get('duration') == 50
