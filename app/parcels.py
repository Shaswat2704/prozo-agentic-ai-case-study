"""Frame-level flags for dark-background scanner photos (no model, Pillow only).

A parcel is a solid bright region. Camera types with light backgrounds are not assessed.
"""
from PIL import Image, ImageFilter, ImageStat

SIZE = 320              # analysis size in pixels
FOREGROUND = 45         # brighter than the dark belt
EMPTY_SHARE = 0.001     # less foreground than this means nothing is there


def _regions(mask):
    """Connected bright regions as (pixel_count, left, top, right, bottom)."""
    width, height = mask.size
    pixels = bytearray(mask.tobytes())
    for start in range(width * height):
        if pixels[start] != 255:
            continue
        pixels[start] = 1
        stack, count = [start], 0
        left, top, right, bottom = width, height, 0, 0
        while stack:
            position = stack.pop()
            count += 1
            y, x = divmod(position, width)
            left, right, top, bottom = min(left, x), max(right, x), min(top, y), max(bottom, y)
            for neighbour, inside in ((position - 1, x > 0), (position + 1, x < width - 1),
                                      (position - width, y > 0), (position + width, y < height - 1)):
                if inside and pixels[neighbour] == 255:
                    pixels[neighbour] = 1
                    stack.append(neighbour)
        yield count, left, top, right, bottom


def _looks_like_parcel(gray, count, left, top, right, bottom):
    width, height = right - left + 1, bottom - top + 1
    if count < 0.012 * gray.width * gray.height or count < 0.55 * width * height:
        return False
    if min(width, height) < 0.09 * max(gray.size):
        return False  # thin rails and edges
    values = sorted(gray.crop((left, top, right + 1, bottom + 1)).tobytes())
    return values[int(len(values) * 0.97)] >= 110  # parcels carry something bright


def _overlap(a, b):
    return a[1] <= b[3] and b[1] <= a[3] and a[2] <= b[4] and b[2] <= a[4]


def frame_flag(image):
    """Return 'NO_PARCEL', 'MULTIPLE_PARCELS' or None."""
    small = image.convert("RGB")
    small.thumbnail((SIZE, SIZE))
    gray = small.convert("L")
    w, h = gray.size
    data = gray.tobytes()
    border = sorted(data[:w] + data[-w:] + data[::w] + data[w - 1::w])
    saturation = ImageStat.Stat(small.convert("HSV")).mean[1]
    if border[len(border) // 2] >= 40 or saturation >= 40:
        return None  # not a dark-background scanner photo
    # Opening removes thin stamped text before looking for solid regions.
    mask = gray.point(lambda v: 255 if v > FOREGROUND else 0)
    mask = mask.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    if mask.histogram()[255] < EMPTY_SHARE * w * h:
        return "NO_PARCEL"
    parcels = [r for r in _regions(mask) if _looks_like_parcel(gray, *r)]
    separate = any(not _overlap(a, b) for i, a in enumerate(parcels) for b in parcels[i + 1:])
    return "MULTIPLE_PARCELS" if separate else None
