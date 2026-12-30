#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
纯标准库生成应用图标（app_icon.png 与多尺寸 Windows app_icon.ico）：
- 主题：深空暗黑黑胶 + 青蓝霓虹音符圆角徽章
- 使用 2x 超采样抗锯齿渲染，输出 256x256 PNG 与含 16/24/32/48/64(DIB) + 128/256(PNG) 的标准 ICO
"""
import argparse
import math
import os
import struct
import zlib


def _clamp_byte(v):
    if v <= 0.0:
        return 0
    if v >= 255.0:
        return 255
    return int(round(v))


def _blend_pixel(buf, width, x, y, r, g, b, a):
    if a <= 0.0:
        return
    idx = (y * width + x) * 4
    alpha = min(1.0, max(0.0, a))
    inv = 1.0 - alpha
    br = buf[idx]
    bg = buf[idx + 1]
    bb = buf[idx + 2]
    ba = buf[idx + 3] / 255.0

    out_a = alpha + ba * inv
    if out_a <= 1e-6:
        return
    out_r = (r * alpha + br * ba * inv) / out_a
    out_g = (g * alpha + bg * ba * inv) / out_a
    out_b = (b * alpha + bb * ba * inv) / out_a

    buf[idx] = _clamp_byte(out_r)
    buf[idx + 1] = _clamp_byte(out_g)
    buf[idx + 2] = _clamp_byte(out_b)
    buf[idx + 3] = _clamp_byte(out_a * 255.0)


def _rounded_rect_sdf(px, py, cx, cy, half_w, half_h, radius):
    dx = abs(px - cx) - (half_w - radius)
    dy = abs(py - cy) - (half_h - radius)
    qx = max(dx, 0.0)
    qy = max(dy, 0.0)
    return math.hypot(qx, qy) + min(max(dx, dy), 0.0) - radius


def _segment_dist(px, py, ax, ay, bx, by):
    vx = bx - ax
    vy = by - ay
    wx = px - ax
    wy = py - ay
    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq <= 1e-9:
        return math.hypot(wx, wy)
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / seg_len_sq))
    cx = ax + t * vx
    cy = ay + t * vy
    return math.hypot(px - cx, py - cy)


def _ellipse_sdf(px, py, cx, cy, rx, ry, angle_rad=0.0):
    dx = px - cx
    dy = py - cy
    cos_a = math.cos(angle_rad)
    sin_a = math.sin(angle_rad)
    lx = dx * cos_a + dy * sin_a
    ly = -dx * sin_a + dy * cos_a
    norm = math.hypot(lx / rx, ly / ry)
    return (norm - 1.0) * min(rx, ry)


def render_icon_rgba(size=512):
    """渲染 RGBA 字节数组（默认 512x512 作为超采样母版）"""
    buf = bytearray(size * size * 4)
    half = size * 0.5
    card_half = size * 0.445
    card_radius = size * 0.215

    # 归一化坐标绘制音符几何参数
    s = float(size)
    note1_cx, note1_cy = s * 0.365, s * 0.655
    note2_cx, note2_cy = s * 0.635, s * 0.585
    head_rx, head_ry = s * 0.095, s * 0.072

    stem1_ax, stem1_ay = s * 0.435, s * 0.640
    stem1_bx, stem1_by = s * 0.435, s * 0.295
    stem2_ax, stem2_ay = s * 0.705, s * 0.570
    stem2_bx, stem2_by = s * 0.705, s * 0.245
    beam_ax, beam_ay = s * 0.435, s * 0.295
    beam_bx, beam_by = s * 0.705, s * 0.245
    stem_r = s * 0.032
    beam_r = s * 0.046

    for y in range(size):
        py = y + 0.5
        ny = py / s
        for x in range(size):
            px = x + 0.5
            nx = px / s

            # 1. 圆角深空底座
            sdf_card = _rounded_rect_sdf(px, py, half, half, card_half, card_half, card_radius)
            if sdf_card > 1.5:
                continue

            card_alpha = max(0.0, min(1.0, 0.75 - sdf_card))

            # 深空暗蓝渐变背景
            bg_t = 0.55 * nx + 0.45 * ny
            base_r = 13.0 + 12.0 * bg_t
            base_g = 17.0 + 22.0 * bg_t
            base_b = 28.0 + 36.0 * bg_t

            # 黑胶唱片中心高光与同心纹路
            dist_center = math.hypot(px - half, py - half)
            vinyl_r = s * 0.345
            if dist_center <= vinyl_r + 1.5:
                vinyl_cov = max(0.0, min(1.0, vinyl_r + 0.5 - dist_center))
                groove = 0.5 + 0.5 * math.sin(dist_center / s * 140.0)
                vr = 19.0 + groove * 7.0
                vg = 24.0 + groove * 10.0
                vb = 36.0 + groove * 14.0
                # 青色霓虹外环
                ring_d = abs(dist_center - vinyl_r * 0.94)
                if ring_d < s * 0.018:
                    glow = 1.0 - ring_d / (s * 0.018)
                    vr += glow * 20.0
                    vg += glow * 130.0
                    vb += glow * 195.0
                base_r = base_r * (1.0 - vinyl_cov) + vr * vinyl_cov
                base_g = base_g * (1.0 - vinyl_cov) + vg * vinyl_cov
                base_b = base_b * (1.0 - vinyl_cov) + vb * vinyl_cov

            # 柔和外框描边
            border_d = abs(sdf_card + s * 0.012)
            if border_d < s * 0.014:
                b_mix = (1.0 - border_d / (s * 0.014)) * 0.65
                base_r = base_r * (1.0 - b_mix) + 56.0 * b_mix
                base_g = base_g * (1.0 - b_mix) + 189.0 * b_mix
                base_b = base_b * (1.0 - b_mix) + 248.0 * b_mix

            _blend_pixel(buf, size, x, y, base_r, base_g, base_b, card_alpha)

            # 2. 青蓝渐变音符（两个符头 + 两根符干 + 顶梁）
            d_head1 = _ellipse_sdf(px, py, note1_cx, note1_cy, head_rx, head_ry, -0.34)
            d_head2 = _ellipse_sdf(px, py, note2_cx, note2_cy, head_rx, head_ry, -0.34)
            d_stem1 = _segment_dist(px, py, stem1_ax, stem1_ay, stem1_bx, stem1_by) - stem_r
            d_stem2 = _segment_dist(px, py, stem2_ax, stem2_ay, stem2_bx, stem2_by) - stem_r
            d_beam = _segment_dist(px, py, beam_ax, beam_ay, beam_bx, beam_by) - beam_r
            d_note = min(d_head1, d_head2, d_stem1, d_stem2, d_beam)

            # 霓虹外发光
            if d_note > 0.0 and d_note < s * 0.075:
                glow_a = ((1.0 - d_note / (s * 0.075)) ** 2) * 0.36 * card_alpha
                _blend_pixel(buf, size, x, y, 56.0, 189.0, 248.0, glow_a)

            if d_note < 1.2:
                note_a = max(0.0, min(1.0, 0.8 - d_note)) * card_alpha
                # 从亮青(#38bdf8)过渡到电光青(#22d3ee / #bae6fd)
                gt = max(0.0, min(1.0, (nx - 0.25) * 1.4 + (0.7 - ny) * 0.6))
                nr = 14.0 + gt * 120.0
                ng = 165.0 + gt * 68.0
                nb = 233.0 + gt * 22.0
                _blend_pixel(buf, size, x, y, nr, ng, nb, note_a)

    return bytes(buf)


def downsample_rgba(src_rgba, src_size, dst_size):
    """使用面积平均将 RGBA 母版高质量缩放到目标尺寸"""
    if src_size == dst_size:
        return src_rgba
    out = bytearray(dst_size * dst_size * 4)
    scale = src_size / float(dst_size)
    for dy in range(dst_size):
        sy0 = dy * scale
        sy1 = (dy + 1) * scale
        iy0 = int(math.floor(sy0))
        iy1 = min(src_size - 1, int(math.floor(sy1 - 1e-9)))
        for dx in range(dst_size):
            sx0 = dx * scale
            sx1 = (dx + 1) * scale
            ix0 = int(math.floor(sx0))
            ix1 = min(src_size - 1, int(math.floor(sx1 - 1e-9)))

            acc_r = acc_g = acc_b = acc_a = total_w = 0.0
            for sy in range(iy0, iy1 + 1):
                wy = min(sy1, sy + 1.0) - max(sy0, float(sy))
                if wy <= 0.0:
                    continue
                for sx in range(ix0, ix1 + 1):
                    wx = min(sx1, sx + 1.0) - max(sx0, float(sx))
                    if wx <= 0.0:
                        continue
                    w = wx * wy
                    idx = (sy * src_size + sx) * 4
                    a = src_rgba[idx + 3] / 255.0
                    acc_r += src_rgba[idx] * a * w
                    acc_g += src_rgba[idx + 1] * a * w
                    acc_b += src_rgba[idx + 2] * a * w
                    acc_a += a * w
                    total_w += w

            out_idx = (dy * dst_size + dx) * 4
            if total_w > 1e-9 and acc_a > 1e-9:
                out_a = acc_a / total_w
                out[out_idx] = _clamp_byte(acc_r / acc_a)
                out[out_idx + 1] = _clamp_byte(acc_g / acc_a)
                out[out_idx + 2] = _clamp_byte(acc_b / acc_a)
                out[out_idx + 3] = _clamp_byte(out_a * 255.0)
    return bytes(out)


def _png_chunk(tag, payload):
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)


def encode_png_rgba(rgba, width, height):
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        start = y * stride
        raw.extend(rgba[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def encode_ico_bmp_entry(rgba, size):
    """编码 32-bit BGRA DIB（自底向上 + 1bpp AND mask），兼容 NSIS 与 Windows 资源工具"""
    xor_data = bytearray(size * size * 4)
    and_stride = ((size + 31) // 32) * 4
    and_data = bytearray(and_stride * size)

    for y in range(size):
        src_y = size - 1 - y
        for x in range(size):
            s_idx = (src_y * size + x) * 4
            d_idx = (y * size + x) * 4
            r, g, b, a = rgba[s_idx], rgba[s_idx + 1], rgba[s_idx + 2], rgba[s_idx + 3]
            xor_data[d_idx] = b
            xor_data[d_idx + 1] = g
            xor_data[d_idx + 2] = r
            xor_data[d_idx + 3] = a
            if a == 0:
                byte_pos = y * and_stride + (x // 8)
                and_data[byte_pos] |= 1 << (7 - (x % 8))

    bih = struct.pack(
        "<IiiHHIIiiII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        len(xor_data) + len(and_data),
        0,
        0,
        0,
        0,
    )
    return bih + bytes(xor_data) + bytes(and_data)


def build_ico(master_rgba, master_size=512):
    sizes = [16, 24, 32, 48, 64, 128, 256]
    entries = []
    for sz in sizes:
        sub = downsample_rgba(master_rgba, master_size, sz)
        if sz >= 128:
            payload = encode_png_rgba(sub, sz, sz)
        else:
            payload = encode_ico_bmp_entry(sub, sz)
        entries.append((sz, payload))

    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    dir_entries = bytearray()
    body = bytearray()
    for sz, payload in entries:
        w_byte = 0 if sz >= 256 else sz
        h_byte = 0 if sz >= 256 else sz
        dir_entries.extend(struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, 32, len(payload), offset))
        body.extend(payload)
        offset += len(payload)
    return header + bytes(dir_entries) + bytes(body)


def generate_icons(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    master = render_icon_rgba(512)
    png_256 = downsample_rgba(master, 512, 256)
    png_bytes = encode_png_rgba(png_256, 256, 256)
    ico_bytes = build_ico(master, 512)

    png_path = os.path.join(out_dir, "app_icon.png")
    ico_path = os.path.join(out_dir, "app_icon.ico")
    with open(png_path, "wb") as f:
        f.write(png_bytes)
    with open(ico_path, "wb") as f:
        f.write(ico_bytes)

    return png_path, ico_path


def main():
    parser = argparse.ArgumentParser(description="生成车载音乐管家 app_icon.png 与 app_icon.ico")
    parser.add_argument(
        "--out-dir",
        default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        help="输出目录（默认仓库根目录）",
    )
    args = parser.parse_args()
    png_path, ico_path = generate_icons(args.out_dir)
    print(f"Generated: {png_path} ({os.path.getsize(png_path)} bytes)")
    print(f"Generated: {ico_path} ({os.path.getsize(ico_path)} bytes)")


if __name__ == "__main__":
    main()
