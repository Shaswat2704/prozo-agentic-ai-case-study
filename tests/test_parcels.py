"""Synthetic frames for the empty and multiple-parcel flags."""
from PIL import Image, ImageDraw

from app.parcels import frame_flag


def frame(*boxes, background=10):
    image = Image.new("RGB", (640, 480), (background,) * 3)
    draw = ImageDraw.Draw(image)
    for box in boxes:
        draw.rectangle(box, fill=(150, 150, 150))
    return image


def test_empty_frame():
    assert frame_flag(frame()) == "NO_PARCEL"


def test_stamped_text_alone_is_not_a_parcel():
    image = frame()
    ImageDraw.Draw(image).text((20, 20), "AWB No: 19108610815360", fill=(255, 215, 0))
    assert frame_flag(image) == "NO_PARCEL"


def test_one_parcel_is_not_flagged():
    assert frame_flag(frame((200, 150, 420, 330))) is None


def test_two_parcels():
    assert frame_flag(frame((60, 100, 240, 300), (380, 150, 580, 380))) == "MULTIPLE_PARCELS"


def test_light_background_is_not_assessed():
    assert frame_flag(frame(background=200)) is None
