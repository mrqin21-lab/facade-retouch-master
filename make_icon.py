# -*- coding: utf-8 -*-
"""生成《外墙精修大师》多尺寸专业应用图标 app.ico 与 web/favicon.png。"""

import os
from PIL import Image, ImageDraw

OUT_DIR = r"E:\外墙精修大师"
WEB_DIR = os.path.join(OUT_DIR, "web")
os.makedirs(WEB_DIR, exist_ok=True)


def draw_icon(size: int = 512) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 深石板蓝圆角矩形底座 + 细微金色外描边
    pad = int(size * 0.04)
    radius = int(size * 0.22)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(24, 30, 40, 255),
        outline=(212, 168, 86, 230),
        width=max(2, int(size * 0.02)),
    )

    # 内部暗渐变质感层（同心微亮顶层）
    pad2 = int(size * 0.09)
    draw.rounded_rectangle(
        [pad2, pad2, size - pad2, int(size * 0.56)],
        radius=int(size * 0.16),
        fill=(34, 43, 58, 120),
    )

    # 主角：金色建筑人字屋檐 + 罗马柱门头立面 + 精致菱形高光（寓意浮雕精修与4K锐利）
    gold = (228, 184, 96, 255)
    gold_soft = (182, 140, 68, 255)
    cream = (242, 236, 224, 255)

    cx = size * 0.50
    roof_y = size * 0.22
    eave_y = size * 0.41
    base_y = size * 0.78

    # 屋顶三角形外檐（双层折线）
    draw.line(
        [(size * 0.18, eave_y), (cx, roof_y), (size * 0.82, eave_y)],
        fill=gold,
        width=max(3, int(size * 0.045)),
        joint="curve",
    )
    # 横向挑檐压顶线
    bar_h = max(3, int(size * 0.036))
    draw.rounded_rectangle(
        [int(size * 0.20), int(eave_y + size * 0.015), int(size * 0.80), int(eave_y + size * 0.015 + bar_h)],
        radius=bar_h // 2,
        fill=gold,
    )

    # 门头浮雕板横条（暖象牙白底 + 金色中线）
    plate_y0 = int(eave_y + size * 0.075)
    plate_y1 = int(eave_y + size * 0.14)
    draw.rounded_rectangle(
        [int(size * 0.27), plate_y0, int(size * 0.73), plate_y1],
        radius=max(2, int(size * 0.015)),
        fill=cream,
    )
    draw.line(
        [(size * 0.34, (plate_y0 + plate_y1) * 0.5), (size * 0.66, (plate_y0 + plate_y1) * 0.5)],
        fill=gold_soft,
        width=max(2, int(size * 0.018)),
    )

    # 三根竖槽简化柱（象征发泡陶瓷罗马柱与精准线条）
    col_top = int(plate_y1 + size * 0.028)
    col_bot = int(base_y - size * 0.04)
    col_w = max(3, int(size * 0.055))
    for fx in (0.28, 0.72):
        x0 = int(size * fx - col_w / 2)
        draw.rounded_rectangle([x0, col_top, x0 + col_w, col_bot], radius=4, fill=cream)

    # 中间拱门 / 精修对角扫描框
    door_w = int(size * 0.18)
    dx0 = int(cx - door_w / 2)
    draw.rounded_rectangle(
        [dx0, int(col_top + size * 0.02), dx0 + door_w, col_bot],
        radius=int(door_w * 0.28),
        outline=gold,
        width=max(2, int(size * 0.024)),
    )
    # 底座踢脚线
    draw.rounded_rectangle(
        [int(size * 0.19), int(col_bot + size * 0.006), int(size * 0.81), int(base_y + size * 0.012)],
        radius=max(2, int(size * 0.018)),
        fill=gold,
    )

    # 右上角四角星芒（象征 4K 锐利提质）
    sx, sy = size * 0.76, size * 0.24
    r_out = size * 0.085
    r_in = size * 0.022
    star = [
        (sx, sy - r_out),
        (sx + r_in, sy - r_in),
        (sx + r_out, sy),
        (sx + r_in, sy + r_in),
        (sx, sy + r_out),
        (sx - r_in, sy + r_in),
        (sx - r_out, sy),
        (sx - r_in, sy - r_in),
    ]
    draw.polygon(star, fill=(255, 224, 138, 255))

    return img


def main():
    master = draw_icon(512)
    ico_path = os.path.join(OUT_DIR, "app.ico")
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    master.save(ico_path, format="ICO", sizes=sizes)

    fav_path = os.path.join(WEB_DIR, "favicon.png")
    master.resize((64, 64), Image.Resampling.LANCZOS).save(fav_path, format="PNG")
    print(f"已生成图标:\n  {ico_path}\n  {fav_path}")


if __name__ == "__main__":
    main()
