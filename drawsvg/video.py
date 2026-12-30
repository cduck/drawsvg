import base64
import os
import shutil
import tempfile

def delay_import_pil():
    try:
        from PIL import Image
    except ImportError as e:
        raise ImportError(
            'Pillow is required to write GIFs with transparency. '
            'Install with `python3 -m pip install "drawsvg[raster]"` '
            'or `python3 -m pip install Pillow`. '
            'See https://github.com/cduck/drawsvg#full-feature-install '
            'for more details.'
        ) from e
    return Image

def delay_import_np_imageio():
    try:
        import numpy as np
        import imageio
    except ImportError as e:
        raise ImportError(
            'Optional dependencies not installed. '
            'Install with `python3 -m pip install "drawsvg[all]"` '
            'or `python3 -m pip install "drawsvg[raster]"`. '
            'See https://github.com/cduck/drawsvg#full-feature-install '
            'for more details.'
        ) from e
    return np, imageio

from .url_encode import bytes_as_data_uri


class RasterVideo:
    def __init__(self, video_data=None, video_file=None, *, _file_handle=None,
                 mime_type='video/mp4'):
        self.video_data = video_data
        self.video_file = video_file
        self._file_handle = _file_handle
        self.mime_type = mime_type
    def save_video(self, fname):
        with open(fname, 'wb') as f:
            if self.video_file is not None:
                with open(self.video_file, 'rb') as source:
                    shutil.copyfileobj(source, f)
            else:
                f.write(self.video_data)
    @staticmethod
    def from_frames(svg_or_raster_frames, to_file=None, fps=10, *,
                    mime_type='video/mp4', file_type=None, _file_handle=None,
                    video_args=None, verbose=False):
        if file_type is None:
            file_type = mime_type.split('/')[-1]
        if to_file is None:
            # Create temp file for video
            _file_handle = tempfile.NamedTemporaryFile(suffix='.'+file_type)
            to_file = _file_handle.name
        if video_args is None:
            video_args = {}
        if file_type == 'gif':
            video_args.setdefault('duration', 1/fps)
        else:
            video_args.setdefault('fps', fps)
        save_video(
                svg_or_raster_frames, to_file, format=file_type,
                verbose=verbose, **video_args)
        return RasterVideo(
                video_file=to_file, _file_handle=_file_handle,
                mime_type=mime_type)
    def _repr_png_(self):
        if self.mime_type.startswith('image/'):
            return self._as_bytes()
        return None
    def _repr_html_(self):
        data_uri = self.as_data_uri()
        if self.mime_type.startswith('video/'):
            return (f'<video controls style="max-width:100%">'
                    f'<source src="{data_uri}" type="{self.mime_type}">'
                    f'Video unsupported.</video>')
        return None
    def _repr_mimebundle_(self, include=None, exclude=None):
        b64 = base64.b64encode(self._as_bytes())
        return {self.mime_type: b64}, {}
    def as_data_uri(self):
        return bytes_as_data_uri(self._as_bytes(), mime=self.mime_type)
    def _as_bytes(self):
        if self.video_data:
            return self.video_data
        else:
            try:
                with open(self.video_file, 'rb') as f:
                    return f.read()
            except TypeError:
                self.video_file.seek(0)
                return self.video_file.read()


def render_svg_frames(frames, align_bottom=False, align_right=False,
                      bg=(255,)*4, verbose=False, **kwargs):
    np, imageio = delay_import_np_imageio()
    if verbose:
        print(f'Rendering {len(frames)} frames: ', end='', flush=True)
    arr_frames = []
    for i, f in enumerate(frames):
        if verbose:
            print(f'{i} ', end='', flush=True)
        if hasattr(f, 'rasterize'):
            png_data = f.rasterize().png_data
        elif hasattr(f, 'png_data'):
            png_data = f.png_data
        else:
            png_data = f
        im = imageio.imread(png_data)
        arr_frames.append(im)
    max_width = max(map(lambda arr:arr.shape[1], arr_frames))
    max_height = max(map(lambda arr:arr.shape[0], arr_frames))

    def mod_frame(arr):
        new_arr = np.zeros((max_height, max_width) + arr.shape[2:],
                           dtype=arr.dtype)
        new_arr[:,:] = bg[:new_arr.shape[-1]]
        if align_bottom:
            slice0 = slice(-arr.shape[0], None)
        else:
            slice0 = slice(None, arr.shape[0])
        if align_right:
            slice1 = slice(-arr.shape[1], None)
        else:
            slice1 = slice(None, arr.shape[1])
        new_arr[slice0, slice1] = arr
        return new_arr
    return list(map(mod_frame, arr_frames))

def _convert_to_transparent_frame(im, Image, alpha_threshold=None):
    '''Convert a frame to an adaptive P-mode image with index 255 reserved
    for transparent pixels.
    '''
    if im.mode != 'RGBA':
        im = im.convert('RGBA')
    alpha = im.getchannel('A')
    adaptive = getattr(Image, 'ADAPTIVE', None)
    if adaptive is None:
        adaptive = Image.Palette.ADAPTIVE
    # Only use colors 0..254 in the palette
    im = im.convert('RGB').convert('P', palette=adaptive, colors=255)
    if alpha_threshold is None:
        if alpha.getextrema()[0] == 0:
            lut = [255 if a == 0 else 0 for a in range(256)]
        else:
            lut = None
    else:
        lut = [255 if a < alpha_threshold else 0 for a in range(256)]
    if lut is not None:
        mask = alpha.point(lut)
        # Mark transparent pixels with palette index 255
        im.paste(255, mask)
    # Adaptive quantization may return a palette with fewer than 256 entries.
    # Pad the RGB palette to 768 bytes so pixel index 255 is inside the
    # color table written to the GIF (GIF89a requires indices to be in range).
    palette = im.getpalette() or []
    palette = list(palette[:768]) + [0] * max(0, 768 - len(palette))
    im.putpalette(palette)
    # The transparency index is 255
    im.info['transparency'] = 255
    return im

def _set_transparent_palette_colors(frames):
    '''Give palette entry 255 distinct unused RGB colors.

    Pillow's multi-frame GIF writer computes each frame's bounding box
    relative to a cleared canvas using the first frame's palette.  If a
    fully transparent frame has exactly the same palette as the first frame,
    Pillow finds no difference and treats the frame as a new global header,
    emitting a second GIF header in the middle of the stream.  Giving entry
    255 (which no pixel uses except as the transparency index) a color that
    is absent from every frame's real colors also keeps Pillow from matching
    a transparent frame against the cleared canvas.

    The first frame and later frames get two different unused colors so that
    their palettes always differ from the cleared canvas palette.
    '''
    palettes = []
    used_colors = set()
    for frame in frames:
        palette = frame.getpalette() or []
        palette = list(palette[:768]) + [0] * max(0, 768 - len(palette))
        palettes.append(palette)
        for i in range(255):
            used_colors.add(tuple(palette[i * 3:i * 3 + 3]))

    colors = []
    candidate = 0
    while len(colors) < 2:
        if candidate > 0xFFFFFF:
            raise ValueError('Unable to find unused transparency colors')
        rgb = ((candidate >> 16) & 0xFF,
               (candidate >> 8) & 0xFF,
               candidate & 0xFF)
        candidate += 1
        if rgb in used_colors:
            continue
        used_colors.add(rgb)
        colors.append(rgb)

    first_color, other_color = colors
    for i, (frame, palette) in enumerate(zip(frames, palettes)):
        palette[255 * 3:256 * 3] = first_color if i == 0 else other_color
        frame.putpalette(palette)

def _frame_to_transparent_pil(frame, np, Image, alpha_threshold=None):
    if isinstance(frame, Image.Image):
        im = frame
    else:
        arr = np.asarray(frame)
        if arr.dtype != np.uint8:
            arr = np.clip(np.rint(arr), 0, 255).astype(np.uint8)
        if arr.ndim == 2:
            im = Image.fromarray(arr, 'L')
        elif arr.ndim == 3 and arr.shape[2] == 1:
            im = Image.fromarray(arr[:, :, 0], 'L')
        elif arr.ndim == 3 and arr.shape[2] == 3:
            im = Image.fromarray(arr, 'RGB')
        elif arr.ndim == 3 and arr.shape[2] == 4:
            im = Image.fromarray(arr, 'RGBA')
        else:
            raise ValueError(f'Unsupported frame shape for GIF: {arr.shape}')
    return _convert_to_transparent_frame(im, Image,
                                         alpha_threshold=alpha_threshold)

def _get_file_format(file, format=None):
    if format is not None:
        return str(format).lower()
    if isinstance(file, (str, bytes, os.PathLike)):
        path = os.fsdecode(file)
        if '.' in os.path.basename(path):
            return path.rsplit('.', 1)[-1].lower()
    return None

def _save_transparent_gif(frames, file, np, verbose=False,
                          alpha_threshold=None, **kwargs):
    Image = delay_import_pil()
    format = kwargs.pop('format', None)
    file_format = _get_file_format(file, format)
    if file_format is not None and file_format != 'gif':
        raise ValueError(
            'gif_transparency=True is only supported for GIF output '
            f'(got {file_format!r})')
    for option in ('transparency', 'palette', 'background'):
        if option in kwargs:
            raise ValueError(
                f'{option!r} cannot be used with gif_transparency=True; '
                'transparent GIF output reserves palette index 255 for '
                'transparency and the GIF background index')

    gif_frames = [
        _frame_to_transparent_pil(frame, np, Image,
                                  alpha_threshold=alpha_threshold)
        for frame in frames
    ]
    _set_transparent_palette_colors(gif_frames)

    duration = kwargs.pop('duration', None)
    fps = kwargs.pop('fps', None)
    if duration is None and fps is not None:
        duration = 1.0 / float(fps)
    loop = kwargs.pop('loop', 0)

    save_kwargs = dict(kwargs)
    save_kwargs.update(
        save_all=True,
        append_images=gif_frames[1:],
        disposal=2,   # Clear the canvas after every frame
        optimize=False,   # Required for a transparent background
        # Older Pillow versions (before 8.3.2) use the background index for
        # the disposal-2 cleared canvas instead of the transparency index.
        # Point the background at index 255 so the cleared canvas is the
        # transparent sentinel rather than opaque index 0.
        background=255,
    )
    if loop is not None:
        save_kwargs['loop'] = loop
    if duration is not None:
        # drawSvg's GIF duration is in seconds; Pillow expects milliseconds
        if isinstance(duration, (list, tuple)):
            save_kwargs['duration'] = [
                int(round(float(d) * 1000)) for d in duration]
        else:
            save_kwargs['duration'] = int(round(float(duration) * 1000))
    if verbose:
        print('Writing transparent GIF with Pillow')
    gif_frames[0].save(file, format='GIF', **save_kwargs)

def save_video(frames, file, verbose=False, **kwargs):
    '''
    Save a series of drawings as a GIF or video.

    Arguments:
        frames: A list of `Drawing`s or a list of `numpy.array`s.
        file: File name or file like object to write the video to.  The
            extension determines the output format.
        align_bottom: If frames are different sizes, align the bottoms of each
            frame in the video.
        align_right: If frames are different sizes, align the right edge of each
            frame in the video.
        bg: If frames are different sizes, fill the background with this color.
            (default is white: (255, 255, 255, 255))
        duration: If writing a GIF, sets the duration of each frame.  In
            transparent GIF mode this is in seconds and is converted to
            milliseconds for Pillow.  Otherwise it is passed verbatim to
            imageio.mimsave() (whose current Pillow GIF writer expects
            milliseconds).
        fps: If writing a video, sets the frame rate in FPS.  In transparent
            GIF mode it is converted to a per-frame duration when duration is
            not given; otherwise it is passed verbatim to imageio.mimsave().
        gif_transparency: If True and writing a GIF, pixels with alpha 0 (or
            alpha below gif_alpha_threshold, if given) are written as
            transparent.  (default is False)
        gif_alpha_threshold: If set, pixels with alpha < gif_alpha_threshold
            are transparent when gif_transparency=True.  If None, only pixels
            with alpha == 0 are transparent.
        **kwargs: Other arguments to imageio.mimsave().  When
            gif_transparency=True, remaining options other than duration,
            fps, loop, and format are passed to Pillow's GIF save(); the
            'transparency', 'palette', and 'background' options are reserved
            and raise ValueError if given.

    '''
    np, imageio = delay_import_np_imageio()
    gif_transparency = kwargs.pop('gif_transparency', False)
    gif_alpha_threshold = kwargs.pop('gif_alpha_threshold', None)
    if not isinstance(frames[0], np.ndarray):
        frames = render_svg_frames(frames, verbose=verbose, **kwargs)
    kwargs.pop('align_bottom', None)
    kwargs.pop('align_right', None)
    kwargs.pop('bg', None)
    if verbose:
        print()
        print(f'Converting to video')
    if gif_transparency:
        _save_transparent_gif(
            frames, file, np, verbose=verbose,
            alpha_threshold=gif_alpha_threshold, **kwargs)
    else:
        imageio.mimsave(file, frames, **kwargs)

def render_spritesheet(frames, row_length=None, verbose=False, **kwargs):
    '''
    Save a series of drawings as a bitmap spritesheet

    Arguments:
        frames: A list of `Drawing`s or a list of `numpy.array`s.
        row_length: The length (in frames) of one row in the spritesheet.
            If not provided, all frames go on one row.
        align_bottom: If frames are different sizes, align the bottoms of each
            frame in the video.
        align_right: If frames are different sizes, align the right edge of each
            frame in the video.
        bg: If frames are different sizes, fill the background with this color.
            (default is white: (255, 255, 255, 255))
        **kwargs: Other arguments to imageio.imsave().

    '''
    np, _ = delay_import_np_imageio()
    if not isinstance(frames[0], np.ndarray):
        frames = render_svg_frames(frames, verbose=verbose, **kwargs)
    kwargs.pop('align_bottom', None)
    kwargs.pop('align_right', None)
    bg = kwargs.pop('bg', (255, 255, 255, 255))

    cols = row_length if row_length is not None else len(frames)
    rows = (len(frames) - 1) // cols + 1

    if rows * cols > len(frames):  # Unfilled final row
        empty_frame = np.zeros(frames[0].shape, dtype=frames[0].dtype)
        empty_frame[..., :] = bg[:empty_frame.shape[-1]]
        frames.extend([empty_frame] * (rows * cols - len(frames)))

    block_arrangement = []
    for row in range(rows):
        next_row_end = (row+1)*cols
        block_arrangement.append([
            [frame] for frame in frames[row*cols:next_row_end]
        ])

    spritesheet = np.block(block_arrangement)
    return spritesheet

def save_spritesheet(frames, file, row_length=None, verbose=False, **kwargs):
    '''
    Save a series of drawings as a bitmap spritesheet

    Arguments:
        frames: A list of `Drawing`s or a list of `numpy.array`s.
        file: File name or file like object to write the spritesheet to.  The
            extension determines the output format.
        row_length: The length (in frames) of one row in the spritesheet.
            If not provided, all frames go on one row.
        align_bottom: If frames are different sizes, align the bottoms of each
            frame in the video.
        align_right: If frames are different sizes, align the right edge of each
            frame in the video.
        bg: If frames are different sizes, fill the background with this color.
            (default is white: (255, 255, 255, 255))
        **kwargs: Other arguments to imageio.imsave().

    '''
    _, imageio = delay_import_np_imageio()
    spritesheet = render_spritesheet(
            frames, row_length=row_length, verbose=verbose, **kwargs)
    kwargs.pop('align_bottom', None)
    kwargs.pop('align_right', None)
    kwargs.pop('bg', None)
    imageio.imsave(file, spritesheet, **kwargs)
