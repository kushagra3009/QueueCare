"""Pure-Python ISO/IEC 18004 QR Code (Byte mode, EC Level M, Versions 1–6) SVG generator."""

from __future__ import annotations

# (version, size, data_codewords, num_blocks, ec_per_block, alignment_centers)
_VERSION_SPECS: tuple[tuple[int, int, int, int, int, tuple[int, ...]], ...] = (
    (1, 21, 16, 1, 10, ()),
    (2, 25, 28, 1, 16, (6, 18)),
    (3, 29, 44, 1, 26, (6, 22)),
    (4, 33, 64, 2, 18, (6, 26)),
    (5, 37, 86, 2, 24, (6, 30)),
    (6, 41, 108, 4, 16, (6, 34)),
)

# GF(256) tables with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = rem[i]
        if factor != 0:
            for j, g in enumerate(gen):
                rem[i + j] ^= _gf_mul(g, factor)
    return rem[len(data) :]


def _format_bits_m(mask_id: int) -> int:
    """Return 15-bit BCH(15,5) format info for EC Level M (00) + mask_id, masked with 0x5412."""
    data = (0b00 << 3) | (mask_id & 0b111)
    rem = data << 10
    gen = 0b10100110111
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= gen << (bit - 10)
    raw = (data << 10) | rem
    return raw ^ 0x5412


def _encode_data_bits(payload: bytes, data_codewords: int) -> list[int]:
    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8)  # Character count (8 bits for Versions 1–9)
    for b in payload:
        push(b, 8)

    cap_bits = data_codewords * 8
    term = min(4, cap_bits - len(bits))
    push(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)

    out: list[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        out.append(byte)

    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(out) < data_codewords:
        out.append(pad_bytes[idx & 1])
        idx += 1
    return out


def _interleave_blocks(
    data: list[int], num_blocks: int, ec_per_block: int
) -> list[int]:
    block_size = len(data) // num_blocks
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    for b in range(num_blocks):
        chunk = data[b * block_size : (b + 1) * block_size]
        data_blocks.append(chunk)
        ec_blocks.append(_rs_remainder(chunk, ec_per_block))

    result: list[int] = []
    for i in range(block_size):
        for blk in data_blocks:
            result.append(blk[i])
    for i in range(ec_per_block):
        for blk in ec_blocks:
            result.append(blk[i])
    return result


def _build_base_matrix(
    size: int, alignment: tuple[int, ...]
) -> tuple[list[list[bool]], list[list[bool]]]:
    grid = [[False] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def set_mod(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            reserved[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_mod(r, c, False)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    set_mod(r, c, True)
                else:
                    set_mod(r, c, False)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        set_mod(6, i, i % 2 == 0)
        set_mod(i, 6, i % 2 == 0)

    # Alignment patterns
    for r0 in alignment:
        for c0 in alignment:
            if (r0 == 6 and c0 == 6) or (r0 == 6 and c0 == size - 7) or (r0 == size - 7 and c0 == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = max(abs(dr), abs(dc)) != 1
                    set_mod(r0 + dr, c0 + dc, val)

    # Dark module
    set_mod(size - 8, 8, True)

    # Reserve format info areas
    for i in range(9):
        if i != 6:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
    for i in range(7):
        reserved[size - 1 - i][8] = True

    return grid, reserved


def _place_codewords(
    grid: list[list[bool]], reserved: list[list[bool]], codewords: list[int]
) -> None:
    size = len(grid)
    all_bits: list[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            all_bits.append((cw >> shift) & 1)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    grid[r][c] = bool(all_bits[bit_idx]) if bit_idx < len(all_bits) else False
                    bit_idx += 1
        upward = not upward
        col -= 2


def _apply_mask_and_format(
    base_grid: list[list[bool]], reserved: list[list[bool]], mask_id: int
) -> list[list[bool]]:
    size = len(base_grid)
    out = [row[:] for row in base_grid]

    for r in range(size):
        for c in range(size):
            if reserved[r][c]:
                continue
            invert = False
            if mask_id == 0:
                invert = (r + c) % 2 == 0
            elif mask_id == 1:
                invert = r % 2 == 0
            elif mask_id == 2:
                invert = c % 3 == 0
            elif mask_id == 3:
                invert = (r + c) % 3 == 0
            elif mask_id == 4:
                invert = (r // 2 + c // 3) % 2 == 0
            elif mask_id == 5:
                invert = ((r * c) % 2 + (r * c) % 3) == 0
            elif mask_id == 6:
                invert = ((r * c) % 2 + (r * c) % 3) % 2 == 0
            elif mask_id == 7:
                invert = ((r + c) % 2 + (r * c) % 3) % 2 == 0
            if invert:
                out[r][c] = not out[r][c]

    fmt = _format_bits_m(mask_id)
    coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords_b = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for idx in range(15):
        bit = bool((fmt >> (14 - idx)) & 1)
        r1, c1 = coords_a[idx]
        r2, c2 = coords_b[idx]
        out[r1][c1] = bit
        out[r2][c2] = bit
    return out


def _penalty_score(grid: list[list[bool]]) -> int:
    size = len(grid)
    score = 0

    # Rule 1: 5+ consecutive same-color modules in row/column
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
            else:
                run = 1
    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
            else:
                run = 1

    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if grid[r][c + 1] == v and grid[r + 1][c] == v and grid[r + 1][c + 1] == v:
                score += 3

    # Rule 4: dark ratio balance
    dark = sum(1 for row in grid for cell in row if cell)
    pct = (dark * 100) // (size * size)
    score += (abs(pct - 50) // 5) * 10
    return score


def encode_qr_matrix(text: str) -> list[list[bool]]:
    payload = text.encode("utf-8")
    for _, size, data_cw, num_blocks, ec_per_block, align in _VERSION_SPECS:
        # Leave 2 bytes overhead for mode (4 bits) + count (8 bits) + terminator (4 bits)
        if len(payload) <= data_cw - 2:
            data_bytes = _encode_data_bits(payload, data_cw)
            codewords = _interleave_blocks(data_bytes, num_blocks, ec_per_block)
            base_grid, reserved = _build_base_matrix(size, align)
            _place_codewords(base_grid, reserved, codewords)
            best_grid = None
            best_score = 10**9
            for mask_id in range(8):
                cand = _apply_mask_and_format(base_grid, reserved, mask_id)
                sc = _penalty_score(cand)
                if sc < best_score:
                    best_score = sc
                    best_grid = cand
            assert best_grid is not None
            return best_grid
    raise ValueError("URL is too long for Version 1–6 QR encoding.")


def render_qr_svg(text: str, *, quiet: int = 4, dark_color: str = "#095958") -> str:
    matrix = encode_qr_matrix(text)
    size = len(matrix)
    total = size + quiet * 2
    rects: list[str] = []
    for r, row in enumerate(matrix):
        for c, cell in enumerate(row):
            if cell:
                rects.append(f'<rect x="{c + quiet}" y="{r + quiet}" width="1" height="1"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="Clinic QR code">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<g fill="{dark_color}">{"".join(rects)}</g></svg>'
    )
