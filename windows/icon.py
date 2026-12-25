"""트레이 아이콘 그림. 맥의 menubar/Icon.swift와 같은 말풍선(public/icon.svg의 좌표)과 같은 표시를 쓴다. 색으로 나누지 않는다."""
from PIL import Image, ImageChops, ImageDraw

SIZE, BIG = 32, 8   # 8배로 그린 뒤 줄인다
MARKS = ("off", "ready", "moving", "recording", "processing", "error")


def _bubble(d: ImageDraw.ImageDraw, at) -> None:
    """말풍선 (icon.svg의 좌표)"""
    d.rounded_rectangle([*at(232, 268), *at(792, 668)], radius=130 * at.k, fill=255)
    d.polygon([at(*p) for p in ((350, 640), (350, 772), (500, 668), (520, 640))], fill=255)


class _At:
    """icon.svg의 좌표를 그림의 좌표로"""
    def __init__(self, k: float, dx: float, dy: float):
        self.k, self.dx, self.dy = k, dx, dy

    def __call__(self, x: float, y: float) -> tuple[float, float]:
        return (x - 232) * self.k + self.dx, (y - 268) * self.k + self.dy


def _badge(d: ImageDraw.ImageDraw, mark: str, u: float, grow: float, fill: int) -> None:
    """오른쪽 아래 표시. grow: 말풍선과 떼어 놓을 빈 둘레"""
    def dot(x, y, r):
        r += grow
        d.ellipse([(x - r) * u, (y - r) * u, (x + r) * u, (y + r) * u], fill=fill)

    def shape(points):
        pts = [(x * u, y * u) for x, y in points]
        d.polygon(pts, fill=fill)
        if grow:
            d.line([*pts, pts[0], pts[1]], fill=fill, width=int(grow * 2 * u), joint="curve")
    if mark == "moving":
        shape([(19, 17.5), (31, 17.5), (26.2, 24.2), (31, 31), (19, 31), (23.8, 24.2)])
    elif mark == "recording":
        dot(24.5, 24.5, 6.5)
    elif mark == "processing":
        for x in (14.5, 21.5, 28.5):
            dot(x, 27.5, 2.6)
    elif mark == "error":
        shape([(23, 15), (31.5, 31), (14.5, 31)])


def draw(mark: str, dark_bar: bool = True, size: int = SIZE) -> Image.Image:
    """dark_bar: 작업 표시줄이 어두우면 흰 아이콘"""
    n = size * BIG
    u = n / 32
    mask = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(mask)
    at = _At(30 / 560 * u, 1 * u, 1.5 * u)
    _bubble(d, at)
    if mark == "off":
        inner = Image.new("L", (n, n), 0)
        ImageDraw.Draw(inner).rounded_rectangle([*at(280, 316), *at(744, 620)], radius=82 * at.k, fill=255)  # 테두리만 남긴다
        mask = ImageChops.subtract(mask, inner)
    else:
        for x, y, h in ((352, 408, 120), (478, 348, 240), (604, 388, 160)):
            d.rounded_rectangle([*at(x, y), *at(x + 68, y + h)], radius=34 * at.k, fill=0)
    if mark not in ("off", "ready"):
        d = ImageDraw.Draw(mask)
        _badge(d, mark, u, 1.8, 0)
        _badge(d, mark, u, 0, 255)
        if mark == "error":
            d.rectangle([22 * u, 20.5 * u, 24 * u, 25.8 * u], fill=0)
            d.rectangle([22 * u, 27.2 * u, 24 * u, 29.2 * u], fill=0)
    mask = mask.resize((size, size), Image.LANCZOS)
    tone = 255 if dark_bar else 28
    out = Image.new("RGBA", (size, size), (tone, tone, tone, 0))
    out.putalpha(mask)
    return out
