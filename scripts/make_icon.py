"""生成 pdf2md.ico（开发期一次性脚本，打包前跑一遍）。

图标和界面左上角的 logo 是同一套形状：蓝色圆角方块 + 白色文档 + 橙色书签。
依赖 Pillow（只在开发机上有，不进安装包）。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SIZE = 256
BLUE = (47, 111, 237, 255)
BLUE_DARK = (30, 78, 190, 255)
WHITE = (255, 255, 255, 255)
LINE = (201, 212, 234, 255)
ORANGE = (245, 158, 11, 255)


def draw(size: int = SIZE) -> Image.Image:
    scale = size / 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    drawer = ImageDraw.Draw(image)

    # 圆角底
    drawer.rounded_rectangle(
        (8 * scale, 8 * scale, 248 * scale, 248 * scale),
        radius=56 * scale, fill=BLUE, outline=BLUE_DARK, width=max(1, int(3 * scale)),
    )

    # 文档纸片
    page = (72 * scale, 58 * scale, 184 * scale, 198 * scale)
    drawer.rounded_rectangle(page, radius=12 * scale, fill=WHITE)

    # 文字线
    for index in range(4):
        y = (92 + index * 22) * scale
        right = (168 - (index == 3) * 34) * scale
        drawer.rounded_rectangle(
            (92 * scale, y, right, y + 9 * scale), radius=4 * scale, fill=LINE
        )

    # 橙色书签（右侧折角）
    tab = (150 * scale, 58 * scale, 184 * scale, 122 * scale)
    drawer.rounded_rectangle(tab, radius=8 * scale, fill=ORANGE)
    drawer.polygon(
        [
            (150 * scale, 108 * scale),
            (167 * scale, 96 * scale),
            (184 * scale, 108 * scale),
        ],
        fill=WHITE,
    )

    # 底部箭头：PDF → MD 的方向感
    drawer.polygon(
        [
            (96 * scale, 206 * scale),
            (124 * scale, 206 * scale),
            (124 * scale, 220 * scale),
            (146 * scale, 220 * scale),
            (110 * scale, 244 * scale),
            (74 * scale, 220 * scale),
            (96 * scale, 220 * scale),
        ],
        fill=ORANGE,
    )
    return image


def main() -> int:
    image = draw(SIZE)
    target = ROOT / "pdf2md.ico"
    image.save(target, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                                            (64, 64), (128, 128), (256, 256)])
    image.save(ROOT / "packaging" / "icon-256.png", format="PNG")
    print(f"icon -> {target} ({target.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
