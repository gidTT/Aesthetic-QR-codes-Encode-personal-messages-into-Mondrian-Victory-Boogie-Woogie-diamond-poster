"""Pure-Python Reed-Solomon codec over GF(256) with error and erasure correction."""

from __future__ import annotations

GF_PRIM = 0x11D


def _init_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= GF_PRIM
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


GF_EXP, GF_LOG = _init_tables()


def gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return GF_EXP[GF_LOG[a] + GF_LOG[b]]


def gf_div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError("GF(256) division by zero")
    if a == 0:
        return 0
    return GF_EXP[(GF_LOG[a] - GF_LOG[b]) % 255]


def gf_pow(a: int, power: int) -> int:
    if power == 0:
        return 1
    if a == 0:
        return 0
    return GF_EXP[(GF_LOG[a] * power) % 255]


def gf_inv(a: int) -> int:
    if a == 0:
        raise ZeroDivisionError("GF(256) inverse of zero")
    return GF_EXP[255 - GF_LOG[a]]


def poly_add(p: list[int], q: list[int]) -> list[int]:
    """Polynomials in ascending degree order: p[i] is coefficient of x^i."""
    n = max(len(p), len(q))
    out = [0] * n
    for i, c in enumerate(p):
        out[i] ^= c
    for i, c in enumerate(q):
        out[i] ^= c
    return out


def poly_scale(p: list[int], s: int) -> list[int]:
    return [gf_mul(c, s) for c in p]


def poly_mul(p: list[int], q: list[int]) -> list[int]:
    out = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        if a == 0:
            continue
        for j, b in enumerate(q):
            if b != 0:
                out[i + j] ^= gf_mul(a, b)
    return out


def poly_eval_asc(p: list[int], x: int) -> int:
    """Evaluate p(x) where p[i] is coefficient of x^i."""
    y = 0
    for c in reversed(p):
        y = gf_mul(y, x) ^ c
    return y


def rs_generator_poly(nsym: int) -> list[int]:
    """Generator polynomial g(x) in ascending degree order: prod_{i=0..nsym-1}(x - alpha^i)."""
    g = [1]
    for i in range(nsym):
        g = poly_mul(g, [GF_EXP[i], 1])  # (alpha^i + x)
    return g


def rs_encode(data: bytes | bytearray, nsym: int) -> bytes:
    """Systematic RS encoding: returns data + nsym parity bytes."""
    if len(data) + nsym > 255:
        raise ValueError("Total RS codeword length must be <= 255")
    g = rs_generator_poly(nsym)
    # Work in descending order for synthetic division
    g_desc = list(reversed(g))
    buf = bytearray(data) + bytearray(nsym)
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(g_desc)):
                buf[i + j] ^= gf_mul(g_desc[j], coef)
    return bytes(data) + bytes(buf[len(data):])


def _rs_syndromes(msg: bytearray, nsym: int) -> list[int]:
    """S[j] = r(alpha^j) where msg[0] is highest-degree x^(n-1)."""
    # Horner in descending coefficient order
    synd = []
    for j in range(nsym):
        x = GF_EXP[j]
        val = 0
        for b in msg:
            val = gf_mul(val, x) ^ b
        synd.append(val)
    return synd


def _berlekamp_massey(synd: list[int]) -> list[int]:
    """Find error locator Sigma(x) (ascending order, Sigma[0]=1) for syndromes."""
    sigma = [1]
    b_poly = [1]
    l_len = 0
    m = 1
    b_val = 1
    for n, s_n in enumerate(synd):
        d = s_n
        for i in range(1, l_len + 1):
            if i < len(sigma):
                d ^= gf_mul(sigma[i], synd[n - i])
        if d == 0:
            m += 1
        elif 2 * l_len <= n:
            t = list(sigma)
            scale = gf_div(d, b_val)
            shifted = [0] * m + poly_scale(b_poly, scale)
            sigma = poly_add(sigma, shifted)
            l_len = n + 1 - l_len
            b_poly = t
            b_val = d
            m = 1
        else:
            scale = gf_div(d, b_val)
            shifted = [0] * m + poly_scale(b_poly, scale)
            sigma = poly_add(sigma, shifted)
            m += 1
    while len(sigma) > 1 and sigma[-1] == 0:
        sigma.pop()
    return sigma


def rs_decode(
    codeword: bytes | bytearray,
    nsym: int,
    erase_pos: list[int] | None = None,
) -> tuple[bytes, int]:
    """Decode RS codeword, correcting up to (nsym - e)//2 errors + e erasures.

    Returns (decoded_message_bytes, num_corrected_positions).
    Raises ValueError if uncorrectable.
    """
    n = len(codeword)
    if n > 255 or n <= nsym:
        raise ValueError("Invalid RS codeword length")

    msg = bytearray(codeword)
    synd = _rs_syndromes(msg, nsym)
    if max(synd) == 0:
        return bytes(msg[:-nsym]), 0

    erasure_indices = sorted(set(erase_pos or []))
    for pos in erasure_indices:
        if not (0 <= pos < n):
            raise ValueError(f"Erasure position out of range: {pos}")

    if len(erasure_indices) > nsym:
        raise ValueError("Too many erasures to decode")

    # Erasure locator Gamma(x) = prod (1 - X_p x)
    gamma = [1]
    for pos in erasure_indices:
        x_p = GF_EXP[(n - 1 - pos) % 255]
        gamma = poly_mul(gamma, [1, x_p])

    # Forney syndromes T(x) = S(x) * Gamma(x) mod x^nsym, sliced from len(erasure_indices)
    forney_full = poly_mul(synd, gamma)[:nsym]
    forney_tail = forney_full[len(erasure_indices):]

    if forney_tail and max(forney_tail) != 0:
        sigma = _berlekamp_massey(forney_tail)
    else:
        sigma = [1]

    num_unknown = len(sigma) - 1
    if 2 * num_unknown + len(erasure_indices) > nsym:
        raise ValueError("Too many errors and erasures")

    # Combined error + erasure locator Lambda(x) = Sigma(x) * Gamma(x)
    lam = poly_mul(sigma, gamma)

    # Find all roots X_p^{-1} of Lambda(x) via Chien search across [0..n-1]
    err_pos: list[int] = []
    for pos in range(n):
        x_inv = GF_EXP[(255 - ((n - 1 - pos) % 255)) % 255]
        if poly_eval_asc(lam, x_inv) == 0:
            err_pos.append(pos)

    if len(err_pos) != len(lam) - 1:
        raise ValueError("Could not locate all errors (uncorrectable)")

    # Error evaluator Omega(x) = S(x) * Lambda(x) mod x^nsym
    omega = poly_mul(synd, lam)[:nsym]

    # Formal derivative Lambda'(x) in GF(2^8): odd terms keep coeff at index-1
    lam_prime = [lam[i] if (i % 2 == 1) else 0 for i in range(1, len(lam))]

    # Forney error magnitude formula for fcr=0: E_p = X_p * Omega(X_p^-1) / Lambda'(X_p^-1)
    for pos in err_pos:
        power = (n - 1 - pos) % 255
        x_p = GF_EXP[power]
        x_inv = GF_EXP[(255 - power) % 255]
        num = gf_mul(x_p, poly_eval_asc(omega, x_inv))
        den = poly_eval_asc(lam_prime, x_inv)
        if den == 0:
            raise ValueError("Zero denominator in Forney algorithm")
        msg[pos] ^= gf_div(num, den)

    if max(_rs_syndromes(msg, nsym)) != 0:
        raise ValueError("Reed-Solomon verification failed after correction")

    return bytes(msg[:-nsym]), len(err_pos)
