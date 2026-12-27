from PIL import Image, ImageDraw

from app import processors as p


def test_yellow_station_text_is_isolated():
    image = Image.new("RGB", (400, 200), (60, 60, 60))
    ImageDraw.Draw(image).rectangle([50, 50, 150, 100], fill=(255, 215, 0))
    overlay = p._yellow_overlay(image)
    assert overlay.size == (161, 111) and overlay.getpixel((80, 55)) == 0


def test_photo_without_yellow_text_is_skipped():
    assert p._yellow_overlay(Image.new("RGB", (400, 200), (200, 200, 200))) is None
