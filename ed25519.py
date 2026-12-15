"""Ed25519 signatures (RFC 8032), pure Python so nothing needs installing. Used only to sign a few public checkpoints, so speed does not matter."""
import hashlib

P = 2 ** 255 - 19
Q = 2 ** 252 + 27742317777372353535851937790883648493


def _inv(x):
    return pow(x, P - 2, P)


D = -121665 * _inv(121666) % P
I = pow(2, (P - 1) // 4, P)


def _xrec(y):
    xx = (y * y - 1) * _inv(D * y * y + 1)
    x = pow(xx, (P + 3) // 8, P)
    if (x * x - xx) % P:
        x = x * I % P
    return P - x if x % 2 else x


BY = 4 * _inv(5) % P
B = (_xrec(BY), BY, 1, _xrec(BY) * BY % P)


def _add(p, q):
    a = (p[1] - p[0]) * (q[1] - q[0]) % P
    b = (p[1] + p[0]) * (q[1] + q[0]) % P
    c = 2 * p[3] * q[3] * D % P
    d = 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(s, p):
    r = (0, 1, 1, 0)
    while s:
        if s & 1:
            r = _add(r, p)
        p = _add(p, p)
        s >>= 1
    return r


def _enc(p):
    zi = _inv(p[2])
    x, y = p[0] * zi % P, p[1] * zi % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _dec(b):
    n = int.from_bytes(b, "little")
    y, s = n & ((1 << 255) - 1), n >> 255
    x = _xrec(y)
    if x & 1 != s:
        x = P - x
    pt = (x, y, 1, x * y % P)
    if (-pt[0] * pt[0] + pt[1] * pt[1] - 1 - D * pt[0] * pt[0] * pt[1] * pt[1]) % P:
        raise ValueError("not a curve point")
    return pt


def _h(m):
    return int.from_bytes(hashlib.sha512(m).digest(), "little")


def _clamp(seed):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(seed):
    a, _ = _clamp(seed)
    return _enc(_mul(a, B))


def sign(seed, msg):
    a, prefix = _clamp(seed)
    A = _enc(_mul(a, B))
    r = _h(prefix + msg) % Q
    Rb = _enc(_mul(r, B))
    s = (r + _h(Rb + A + msg) * a) % Q
    return Rb + s.to_bytes(32, "little")


def verify(pub, msg, sig):
    try:
        if len(sig) != 64 or len(pub) != 32:
            return False
        R = _dec(sig[:32])
        A = _dec(pub)
        s = int.from_bytes(sig[32:], "little")
        if s >= Q:
            return False
        h = _h(sig[:32] + pub + msg)
        l, r = _mul(s, B), _add(R, _mul(h, A))
        return (l[0] * r[2] - r[0] * l[2]) % P == 0 and (l[1] * r[2] - r[1] * l[2]) % P == 0
    except Exception:
        return False
