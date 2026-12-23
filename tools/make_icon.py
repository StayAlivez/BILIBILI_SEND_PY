"""生成 BiliGo 应用图标 assets/biligo.ico（B 站粉蓝渐变 + 白色弹幕气泡）。"""

from pathlib import Path

from PIL import Image, ImageDraw


def render(size: int = 512) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # 粉 -> 蓝渐变底
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    pink = (251, 114, 153)
    blue = (0, 174, 236)
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * size)
            px[x, y] = (
                int(pink[0] + (blue[0] - pink[0]) * t),
                int(pink[1] + (blue[1] - pink[1]) * t),
                int(pink[2] + (blue[2] - pink[2]) * t),
                255,
            )
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((8, 8, size - 8, size - 8), radius=int(size * 0.27), fill=255)
    img.paste(grad, (0, 0), mask)
    draw = ImageDraw.Draw(img)
    # 白色弹幕气泡
    bw, bh = size * 0.56, size * 0.40
    bx, by = (size - bw) / 2, (size - bh) / 2 - size * 0.04
    draw.rounded_rectangle((bx, by, bx + bw, by + bh), radius=int(bh * 0.34), fill=(255, 255, 255, 255))
    draw.polygon(
        [
            (bx + bw * 0.28, by + bh - 4),
            (bx + bw * 0.24, by + bh + size * 0.12),
            (bx + bw * 0.47, by + bh - 4),
        ],
        fill=(255, 255, 255, 255),
    )
    for i in range(3):
        w = bw * (0.46 - i * 0.09)
        y = by + bh * 0.30 + i * bh * 0.20
        width = max(6, int(size * 0.055))
        draw.rounded_rectangle(
            (bx + bw * 0.20, y - width / 2, bx + bw * 0.20 + w, y + width / 2),
            radius=width // 2,
            fill=(251, 114, 153, 255),
        )
    return img


def main() -> None:
    target = Path(__file__).resolve().parent.parent / "assets" / "biligo.ico"
    target.parent.mkdir(parents=True, exist_ok=True)
    base = render(512)
    base.save(target, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    base.save(target.with_suffix(".png"), format="PNG")
    print("已生成", target)


if __name__ == "__main__":
    main()
