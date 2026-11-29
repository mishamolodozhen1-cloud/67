# -*- coding: utf-8 -*-
"""
RPL_Trophy.py - procedural, fully reproducible Blender model of the
Russian Premier League (RPL) champion trophy.

Tested with Blender 4.5 LTS (Cycles).  Units: metres, +Z up, front = -Y.

Run headless:
    blender -b -P RPL_Trophy.py -- --out ./RPL_Trophy_out [options]

Options (after the "--"):
    --out DIR          output folder (default: folder of this script)
    --no-export        skip .blend / .glb / .gltf writing
    --qa               run geometry QA (manifold, normals, interpenetration)
    --render VIEWS     comma list: front,back,left,right,top,three_quarter,
                       crown,base,reference  or "all"
    --turntable N      render N-frame 360 turntable (+ mp4 via ffmpeg)
    --samples N        Cycles samples for stills (default 160)
    --res WxH          still resolution (default 1200x1800)
    --hdri PATH        studio HDRI for the presentation scene (optional)

Inside the Blender UI: open this file in the Text Editor and press Run Script;
the model and the presentation scene are rebuilt (no files are written).

Construction summary (derived from the reference photograph):
  * Crown  - 10 silver ribbons on the great circles perpendicular to the ten
             3-fold axes of an icosahedron, 5-fold axis vertical. This weave
             produces exactly the motif seen on the trophy: a small pentagon
             (flat top, point down) at 26.6 deg elevation holding the black
             bear emblem, a pentagram of ribbons around it with one ray to the
             top, a nearly horizontal ribbon over the emblem and diamond /
             hexagon openings below.  Ribbons are truly woven: alternating
             over/under at all 90 crossings, with real thickness.
  * Gold   - 6 twisted gold ribbons rise from a gold collar on the base,
             converge into a narrow twisted neck that passes through the
             bottom pentagon of the ball and open up inside the ball as a
             woven gold cage (visible through the silver openings).
  * Stem   - 12 silver ribbons on a one-sheet hyperboloid (6 per direction),
             woven over/under, straight rulings that give the characteristic
             waist; at the top they bend smoothly and wrap the lower ball.
  * Base   - 4 stacked hexagonal tiers (slightly tapered and twisted),
             chamfered, with 18 blank plaques for engraving.
"""

import bpy
import bmesh
import math
import os
import sys
import json
import time
import argparse
import subprocess
import numpy as np
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree


# =============================================================================
#  CONFIGURATION  (all dimensions in metres)
# =============================================================================
class C:
    # ---- crown (outer silver ball) ----
    BALL_C = np.array([0.0, 0.0, 0.538])
    BALL_R = 0.110              # ribbon centre-line radius (ball  ~ 0.227 m dia)
    BAND_HW_DEG = 3.95          # half width of crown ribbons (deg of arc)
    BAND_T = 0.0019             # ribbon thickness
    BAND_WEAVE = 0.00118        # radial over/under offset at crossings
    BAND_SAMPLES = 240

    # ---- emblem ----
    EMB_OVERLAP = 0.0007        # bear head overlaps the ribbon inner edges

    # ---- silver stem (hyperboloid of one sheet) ----
    STEM_Z0 = 0.282             # waist height
    STEM_A = 0.037              # waist radius
    STEM_K = 0.28               # slope of rulings (tan of tilt from vertical)
    STEM_FOOT_Z = 0.0995        # ribbons are seated 0.5 mm into the base top
    STEM_T = 0.0022
    STEM_WEAVE = 0.0015
    STEM_W_FOOT = 0.0175
    STEM_W_WAIST = 0.0140
    STEM_W_BALL = 0.0160
    HUG_R = 0.1152              # radius on which the ribbons wrap the ball
    HUG_BLEND = 0.022
    HUG_LAT_END = -29.0         # where the wrapped ends finish (deg latitude)
    STEM_SPACING = 0.0022

    # ---- gold ----
    GOLD_T = 0.0018
    GOLD_NECK_A = 0.0072        # neck radius (passes through bottom pentagon)
    GOLD_FOOT_Z = 0.1095        # seated 0.5 mm into the gold collar
    GOLD_FOOT_R = 0.040
    GOLD_R = 0.090              # inner gold cage radius
    GOLD_WEAVE = 0.0014
    GOLD_W_FOOT = 0.0140
    GOLD_W_NECK = 0.0075
    GOLD_W_CAGE = 0.0290
    GOLD_S1_LAT = -50.0
    GOLD_AZ_ADV = 28.0
    GOLD_HEADING = 36.0
    GOLD_ARC_OVER = -2.0        # end just before the apex: arcs never cross
    GOLD_SPACING = 0.0020

    # ---- base: (circumradius, z0, z1, twist deg) bottom -> top ----
    TIERS = [(0.0880, 0.0000, 0.0260, 0.0),
             (0.0845, 0.0275, 0.0500, -4.0),
             (0.0810, 0.0515, 0.0740, -8.0),
             (0.0775, 0.0755, 0.1000, -12.0)]
    TIER_BEVEL = 0.0012
    COLLAR = (0.049, 0.031, 0.1000, 0.1100)   # outer R, inner R, z0, z1

    UV_SCALE = 0.04             # metres per texture tile


TROPHY_COLL = "RPL_Trophy"
WEAVE_WARN = []
LIGHT_SCALE = [1.0]
STEM_DEBUG = []
COLL_NAMES = ["Crown", "Silver Structure", "Gold Structure", "Stem",
              "Base", "Emblem", "Details"]


# =============================================================================
#  SMALL MATH HELPERS
# =============================================================================
def nrm(v, axis=-1):
    v = np.asarray(v, float)
    n = np.linalg.norm(v, axis=axis, keepdims=True)
    n[n == 0] = 1.0
    return v / n


def smoothstep(e0, e1, x):
    t = np.clip((np.asarray(x, float) - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def smax(a, b, k):
    h = np.maximum(k - np.abs(a - b), 0.0) / k
    return np.maximum(a, b) + h * h * k * 0.25


def rotate_about(v, axis, ang):
    """Rodrigues rotation of vectors v (n,3) about unit axes (n,3) by ang (n,)."""
    c = np.cos(ang)[:, None]
    s = np.sin(ang)[:, None]
    d = np.sum(axis * v, axis=1)[:, None]
    return v * c + np.cross(axis, v) * s + axis * d * (1.0 - c)


def arc_length(P):
    d = np.linalg.norm(np.diff(P, axis=0), axis=1)
    return np.concatenate([[0.0], np.cumsum(d)])


def interp_rows(s_new, s, A):
    A = np.asarray(A, float)
    if A.ndim == 1:
        return np.interp(s_new, s, A)
    return np.stack([np.interp(s_new, s, A[:, j]) for j in range(A.shape[1])], 1)


def tangents(P, closed=False):
    if closed:
        T = np.roll(P, -1, 0) - np.roll(P, 1, 0)
    else:
        T = np.gradient(P, axis=0)
    return nrm(T)


def rmf(P, T, U0):
    """Rotation minimising frame (double reflection, Wang et al. 2008)."""
    n = len(P)
    U = np.zeros_like(P)
    U[0] = nrm(U0 - np.dot(U0, T[0]) * T[0])
    for i in range(n - 1):
        v1 = P[i + 1] - P[i]
        c1 = v1 @ v1
        if c1 < 1e-18:
            U[i + 1] = U[i]
            continue
        rL = U[i] - (2.0 / c1) * (v1 @ U[i]) * v1
        tL = T[i] - (2.0 / c1) * (v1 @ T[i]) * v1
        v2 = T[i + 1] - tL
        c2 = v2 @ v2
        U[i + 1] = rL if c2 < 1e-18 else rL - (2.0 / c2) * (v2 @ rL) * v2
        U[i + 1] = nrm(U[i + 1] - (U[i + 1] @ T[i + 1]) * T[i + 1])
    return U


def rot_to(a, b):
    a = nrm(a)
    b = nrm(b)
    v = np.cross(a, b)
    c = float(a @ b)
    if np.linalg.norm(v) < 1e-12:
        return np.eye(3)
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx * (1.0 / (1.0 + c))


def rz(t):
    c, s = math.cos(t), math.sin(t)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])


def chaikin(pts, it=2, closed=True):
    P = np.asarray(pts, float)
    for _ in range(it):
        Q = []
        n = len(P)
        rng = range(n) if closed else range(n - 1)
        for i in rng:
            a, b = P[i], P[(i + 1) % n]
            Q.append(0.75 * a + 0.25 * b)
            Q.append(0.25 * a + 0.75 * b)
        P = np.array(Q)
    return P


# =============================================================================
#  ICOSAHEDRAL ORIENTATION OF THE CROWN
# =============================================================================
def icosa_frame():
    """Return (R, ico5, tri3): rotation that puts a 5-fold axis on +Z and an
    upper-ring 5-fold axis (the emblem) towards the viewer (-Y); the 12
    icosahedron vertex directions and 20 face-centre directions (rotated)."""
    phi = (1 + 5 ** 0.5) / 2
    raw = []
    for a in (-1, 1):
        for b in (-phi, phi):
            raw += [(0, a, b), (a, b, 0), (b, 0, a)]
    raw = np.array(raw, float)
    faces = []
    import itertools
    for i, j, k in itertools.combinations(range(12), 3):
        if all(abs(np.linalg.norm(raw[p] - raw[q]) - 2) < 1e-6
               for p, q in ((i, j), (j, k), (i, k))):
            faces.append(raw[i] + raw[j] + raw[k])
    ico = nrm(raw)
    tri = nrm(np.array(faces))
    R0 = rot_to(np.array([0, 1, phi]), np.array([0, 0, 1.0]))
    up = [R0 @ v for v in ico if 0.3 < (R0 @ v)[2] < 0.6][0]
    R = rz(-math.pi / 2 - math.atan2(up[1], up[0])) @ R0
    return R, (R @ ico.T).T, (R @ tri.T).T


def unique_lines(vs):
    out = []
    for v in vs:
        if not any(abs(abs(v @ u) - 1) < 1e-6 for u in out):
            out.append(v)
    return np.array(out)


def weave_values(normals):
    """For a set of great circles, return per circle the sorted list of
    (angle, +1/-1) crossing values of a consistent alternating weave
    (checkerboard parity rule) together with the circle bases."""
    n = len(normals)
    bases = []
    for nv in normals:
        ref = np.array([0.0, 0.0, 1.0]) if abs(nv[2]) < 0.9 else np.array([1.0, 0, 0])
        u = nrm(np.cross(nv, ref))
        v = np.cross(nv, u)
        bases.append((u, v))

    def parity(q):
        return int(np.sum(normals @ q > 0)) % 2

    cross = [[] for _ in range(n)]
    eps = 1e-3
    for i in range(n):
        for j in range(i + 1, n):
            x0 = nrm(np.cross(normals[i], normals[j]))
            for x in (x0, -x0):
                res = {}
                for a, b in ((i, j), (j, i)):
                    d = np.cross(normals[a], x)
                    q = nrm(x + eps * d + eps * eps * normals[a])
                    res[a] = 1 if parity(q) == 0 else -1
                assert res[i] != res[j]
                ca = float(normals[i] @ normals[j])
                sa = float(np.linalg.norm(np.cross(normals[i], normals[j])))
                for a in (i, j):
                    u, v = bases[a]
                    ang = math.atan2(x @ v, x @ u) % (2 * math.pi)
                    cross[a].append((ang, res[a], x, ca, sa))
    for a in range(n):
        cross[a].sort(key=lambda t: t[0])
    return cross, bases


def cosine_profile(x, xs, vals, period=None, lead=None):
    """Smooth (C1) interpolation of +-1 weave values located at xs."""
    xs = np.asarray(xs, float)
    vals = np.asarray(vals, float)
    out = np.empty_like(np.asarray(x, float))
    if period is not None:
        xs_ext = np.concatenate([xs - period, xs, xs + period])
        v_ext = np.concatenate([vals, vals, vals])
    else:
        xs_ext, v_ext = xs, vals
        if lead is not None:          # ramp from 0 at lead[0] to first value
            xs_ext = np.concatenate([[lead], xs_ext])
            v_ext = np.concatenate([[0.0], v_ext])
    for k, xv in enumerate(np.asarray(x, float)):
        j = np.searchsorted(xs_ext, xv) - 1
        if j < 0:
            out[k] = v_ext[0]
        elif j >= len(xs_ext) - 1:
            out[k] = v_ext[-1]
        else:
            t = (xv - xs_ext[j]) / (xs_ext[j + 1] - xs_ext[j])
            w = (1 - math.cos(math.pi * t)) * 0.5
            out[k] = v_ext[j] * (1 - w) + v_ext[j + 1] * w
    return out


def overlap_half_length(w, cos_a, sin_a, margin=0.002):
    """Half length (along a ribbon) of the zone where two ribbons of width w,
    crossing at angle a, overlap in plan view."""
    return 0.5 * w * (1.0 + abs(cos_a)) / max(abs(sin_a), 1e-3) + margin


def plateau_profile(x, xs, vals, hz, period=None, lead=None, warn=None, bounds=None):
    """Weave height profile: holds +-1 over every crossing's overlap zone
    [xs-hz, xs+hz] and changes level only in the free gap between zones."""
    x = np.asarray(x, float)
    xs = np.asarray(xs, float)
    vals = np.asarray(vals, float)
    hz = np.asarray(hz, float)
    if period is not None:
        xs = np.concatenate([xs - period, xs, xs + period])
        vals = np.concatenate([vals, vals, vals])
        hz = np.concatenate([hz, hz, hz])
    if bounds is not None:
        b = np.asarray(bounds[0], float)
        e = np.asarray(bounds[1], float)
    else:
        b = xs - hz
        e = xs + hz
    out = np.empty_like(x)
    for k in range(len(xs) - 1):
        if vals[k] != vals[k + 1] and b[k + 1] < e[k] and warn is not None:
            warn.append((float(xs[k]), float(xs[k + 1])))
    for idx, xv in enumerate(x):
        j = np.searchsorted(xs, xv) - 1
        if j < 0:
            if lead is not None and xv >= lead and b[0] > lead:
                out[idx] = vals[0] * smoothstep(lead, b[0], xv)
            elif lead is not None and xv < lead:
                out[idx] = 0.0
            else:
                out[idx] = vals[0]
            continue
        if j >= len(xs) - 1:
            out[idx] = vals[-1]
            continue
        v0, v1 = vals[j], vals[j + 1]
        g0, g1 = e[j], b[j + 1]
        if g1 <= g0:                       # zones touch: switch at the midpoint
            g0 = g1 = 0.5 * (xs[j] + xs[j + 1])
            g0 -= 1e-9
            g1 += 1e-9
        if xv <= g0:
            out[idx] = v0
        elif xv >= g1:
            out[idx] = v1
        else:
            t = (xv - g0) / (g1 - g0)
            out[idx] = v0 + (v1 - v0) * (t * t * t * (t * (t * 6 - 15) + 10))
    return out


# =============================================================================
#  MESH CONSTRUCTION
# =============================================================================
def chamfer_profile(w, t, c):
    """8-point chamfered rectangle in (b, n) coords, CCW."""
    hw, ht = w * 0.5, t * 0.5
    c = min(c, ht * 0.45, hw * 0.45)
    return np.array([[hw, -ht + c], [hw, ht - c], [hw - c, ht], [-hw + c, ht],
                     [-hw, ht - c], [-hw, -ht + c], [-hw + c, -ht], [hw - c, -ht]])


def sweep(P, N, W, thick, closed=False, chamfer=0.00045, start_cut=None, T=None, ring_fn=None):
    """Sweep a chamfered rectangular profile along centre-line P.
    N: ribbon face normals, W: widths. Returns verts, faces, loop-uvs.
    start_cut: (plane_point, plane_normal) - first ring is slid along the
    tangent onto that plane (clean seating cut against the base)."""
    P = np.asarray(P, float)
    n = len(P)
    T = tangents(P, closed) if T is None else np.asarray(T, float)
    N = nrm(N - np.sum(N * T, 1)[:, None] * T)
    B = np.cross(T, N)
    m = 8
    rings = np.zeros((n, m, 3))
    for i in range(n):
        prof = chamfer_profile(W[i], thick, chamfer)
        if ring_fn is not None:
            rings[i] = ring_fn(i, prof)
        else:
            rings[i] = P[i] + prof[:, :1] * B[i] + prof[:, 1:] * N[i]
    if start_cut is not None:
        pp, pn = np.asarray(start_cut[0]), np.asarray(start_cut[1])
        for j in range(m):
            v = rings[0, j]
            t = T[0]
            denom = t @ pn
            if abs(denom) > 1e-9:
                rings[0, j] = v + t * ((pp - v) @ pn) / denom
    verts = rings.reshape(-1, 3)
    # uv: u along length, v around profile
    s = arc_length(P)
    if closed:
        s_close = s[-1] + np.linalg.norm(P[0] - P[-1])
    prof0 = chamfer_profile(np.mean(W), thick, chamfer)
    pv = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(np.vstack([prof0, prof0[:1]]), axis=0), axis=1))])
    faces, uvs = [], []
    S = C.UV_SCALE
    segs = n if closed else n - 1
    for i in range(segs):
        i2 = (i + 1) % n
        u0 = s[i] / S
        u1 = (s_close if (closed and i2 == 0) else s[i2]) / S
        for j in range(m):
            j2 = (j + 1) % m
            faces.append((i * m + j, i2 * m + j, i2 * m + j2, i * m + j2))
            uvs += [(u0, pv[j] / S), (u1, pv[j] / S), (u1, pv[j + 1] / S), (u0, pv[j + 1] / S)]
    if not closed:
        f0 = tuple(range(m))                         # start cap (normal -T)
        f1 = tuple((n - 1) * m + j for j in reversed(range(m)))
        for f in (f0, f1):
            faces.append(f)
            for vi in f:
                vv = verts[vi]
                uvs.append(((vv[0] + vv[2]) / S, (vv[1] + vv[2]) / S))
    return verts, faces, uvs


def tip_width(s, L, w, tip):
    """Round (semi-circular) ribbon end over the last `tip` metres."""
    x = np.clip((s - (L - tip)) / tip, 0, 1)
    return np.maximum(w * np.sqrt(np.clip(1 - x * x, 0, 1)), 0.0042)


def make_object(name, verts, faces, uvs=None, mat=None, sharp_deg=40.0, colls=()):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in np.asarray(verts, float)], [], [tuple(f) for f in faces])
    me.validate(clean_customdata=False)
    if uvs is not None:
        uvl = me.uv_layers.new(name="UVMap")
        flat = np.asarray(uvs, float).ravel()
        if len(flat) == len(me.loops) * 2:
            uvl.data.foreach_set("uv", flat)
    # consistent outward normals
    bm = bmesh.new()
    bm.from_mesh(me)
    ngons = [f for f in bm.faces if len(f.verts) > 4]          # tris/quads only (tangent export)
    if ngons:
        bmesh.ops.triangulate(bm, faces=ngons, quad_method='BEAUTY', ngon_method='BEAUTY')
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(me)
    bm.free()
    me.shade_smooth()
    me.set_sharp_from_angle(angle=math.radians(sharp_deg))
    obj = bpy.data.objects.new(name, me)
    if mat is not None:
        me.materials.append(mat)
    # origin at bounding-box centre, transforms stay identity rot/scale
    co = np.array([v.co[:] for v in me.vertices])
    ctr = (co.min(0) + co.max(0)) * 0.5
    me.transform(Matrix.Translation(Vector((-ctr).tolist())))
    obj.location = Vector(ctr.tolist())
    for c in colls:
        c.objects.link(obj)
    return obj


def box_uvs(verts, faces):
    uvs = []
    S = C.UV_SCALE
    V = np.asarray(verts)
    for f in faces:
        p = V[list(f)]
        nrml = np.cross(p[1] - p[0], p[2] - p[0])
        ax = int(np.argmax(np.abs(nrml)))
        a, b = [(1, 2), (0, 2), (0, 1)][ax]
        for vi in f:
            uvs.append((V[vi][a] / S, V[vi][b] / S))
    return uvs


def bm_to_arrays(bm):
    bm.verts.index_update()
    verts = [v.co[:] for v in bm.verts]
    faces = [tuple(v.index for v in f.verts) for f in bm.faces]
    return verts, faces


# =============================================================================
#  MATERIALS & PROCEDURAL TEXTURES
# =============================================================================
def _periodic_noise(n, sx, sy, seed):
    rng = np.random.default_rng(seed)
    F = np.fft.fft2(rng.standard_normal((n, n)))
    fy = np.fft.fftfreq(n)[:, None]
    fx = np.fft.fftfreq(n)[None, :]
    h = np.real(np.fft.ifft2(F * np.exp(-(fx / sx) ** 2 - (fy / sy) ** 2)))
    return (h - h.mean()) / (h.std() + 1e-12)


def make_textures(tex_dir):
    os.makedirs(tex_dir, exist_ok=True)
    n = 512
    # polishing marks: long streaks along U (ribbon length) + soft waviness
    streak = _periodic_noise(n, 0.004, 0.35, 11)
    wave = _periodic_noise(n, 0.02, 0.02, 12)
    h = 0.6 * streak + 0.4 * wave
    gx = (np.roll(h, -1, 1) - np.roll(h, 1, 1)) * 0.5
    gy = (np.roll(h, -1, 0) - np.roll(h, 1, 0)) * 0.5
    k = 0.35
    nn = nrm(np.stack([-gx * k, -gy * k, np.ones_like(h)], -1))
    normal_rgb = nn * 0.5 + 0.5

    def mr(lo, hi, seed):
        r = 0.7 * _periodic_noise(n, 0.006, 0.5, seed) + 0.3 * _periodic_noise(n, 0.03, 0.03, seed + 1)
        r = (r - r.min()) / (r.max() - r.min())
        rough = lo + (hi - lo) * r
        return np.stack([np.ones_like(rough), rough, np.ones_like(rough)], -1)

    imgs = {}
    for name, arr in (("T_Metal_Normal", normal_rgb),
                      ("T_Silver_MR", mr(0.18, 0.24, 21)),
                      ("T_Gold_MR", mr(0.15, 0.22, 31))):
        img = bpy.data.images.get(name) or bpy.data.images.new(name, n, n, alpha=False)
        rgba = np.concatenate([arr, np.ones((n, n, 1))], -1).astype(np.float32)
        img.pixels.foreach_set(rgba.ravel())
        path = os.path.join(tex_dir, name + ".png")
        img.filepath_raw = path
        img.file_format = 'PNG'
        img.save()
        img.colorspace_settings.name = 'Non-Color'
        imgs[name] = img
    return imgs


def _principled(mat):
    mat.use_nodes = True
    nt = mat.node_tree
    for nd in list(nt.nodes):
        nt.nodes.remove(nd)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (400, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (100, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return nt, bsdf


def make_metal(name, color, rough, imgs, mr_name, normal_strength=0.12):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    nt, bsdf = _principled(mat)
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Metallic"].default_value = 1.0
    bsdf.inputs["Roughness"].default_value = rough
    if imgs is not None:
        uv = nt.nodes.new("ShaderNodeUVMap")
        uv.location = (-900, 0)
        if mr_name:
            mrt = nt.nodes.new("ShaderNodeTexImage")
            mrt.image = imgs[mr_name]
            mrt.location = (-600, 150)
            sep = nt.nodes.new("ShaderNodeSeparateColor")
            sep.location = (-300, 150)
            nt.links.new(uv.outputs["UV"], mrt.inputs["Vector"])
            nt.links.new(mrt.outputs["Color"], sep.inputs["Color"])
            nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
            nt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])
        nt_tex = nt.nodes.new("ShaderNodeTexImage")
        nt_tex.image = imgs["T_Metal_Normal"]
        nt_tex.location = (-600, -200)
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.location = (-300, -200)
        nm.inputs["Strength"].default_value = normal_strength
        nt.links.new(uv.outputs["UV"], nt_tex.inputs["Vector"])
        nt.links.new(nt_tex.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    mat.diffuse_color = (*color, 1.0)
    mat.metallic = 1.0
    mat.roughness = rough
    return mat


def make_dielectric(name, color, rough, coat=0.0):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    nt, bsdf = _principled(mat)
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Metallic"].default_value = 0.0
    bsdf.inputs["Roughness"].default_value = rough
    if coat > 0:
        bsdf.inputs["Coat Weight"].default_value = coat
        bsdf.inputs["Coat Roughness"].default_value = 0.05
    mat.diffuse_color = (*color, 1.0)
    mat.roughness = rough
    return mat


def make_materials(tex_dir):
    imgs = make_textures(tex_dir) if tex_dir else None
    M = {}
    # physically based F0 colours (linear): silver ~(0.97,0.96,0.92) gold ~(1.0,0.77,0.34)
    M["silver"] = make_metal("M_Silver_Polished", (0.955, 0.945, 0.925), 0.20, imgs, "T_Silver_MR", 0.025)
    M["silver_satin"] = make_metal("M_Silver_Plaque", (0.94, 0.935, 0.92), 0.28, imgs, None, 0.06)
    M["gold"] = make_metal("M_Gold_Polished", (1.0, 0.71, 0.29), 0.18, imgs, "T_Gold_MR", 0.025)
    M["black"] = make_dielectric("M_Emblem_BlackEnamel", (0.012, 0.012, 0.014), 0.12, coat=0.6)
    M["white"] = make_dielectric("M_Emblem_WhiteEnamel", (0.86, 0.86, 0.85), 0.18, coat=0.4)
    return M


# =============================================================================
#  CROWN: woven silver ball
# =============================================================================
def build_crown_bands(M, colls):
    R, ico5, tri3 = icosa_frame()
    normals = unique_lines(tri3)              # 10 great circles
    cross, bases = weave_values(normals)
    c = C.BALL_C
    objs = []
    w = 2 * C.BALL_R * math.radians(C.BAND_HW_DEG)
    for i, nv in enumerate(normals):
        u, v = bases[i]
        angs = [t[0] for t in cross[i]]
        vals = [t[1] for t in cross[i]]
        # alternation check (true weave)
        assert all(vals[k] != vals[(k + 1) % len(vals)] for k in range(len(vals)))
        phis = np.linspace(0, 2 * math.pi, C.BAND_SAMPLES, endpoint=False)
        hz = [overlap_half_length(w, t[3], t[4], 0.0012) / C.BALL_R for t in cross[i]]
        nw = len(WEAVE_WARN)
        off = plateau_profile(phis, angs, vals, hz, period=2 * math.pi, warn=WEAVE_WARN) * C.BAND_WEAVE
        if len(WEAVE_WARN) > nw:
            print("[RPL] crown band %d: %d tight weave transitions" % (i + 1, len(WEAVE_WARN) - nw))
        radial = np.cos(phis)[:, None] * u + np.sin(phis)[:, None] * v
        P = c + radial * (C.BALL_R + off)[:, None]
        verts, faces, uvs = sweep(P, radial, np.full(len(P), w), C.BAND_T, closed=True)
        objs.append(make_object("Crown_SilverBand_%02d" % (i + 1), verts, faces, uvs,
                                M["silver"], colls=colls))
    return objs, (R, ico5, tri3, normals)


# =============================================================================
#  EMBLEM: pentagonal plate with bear head in black enamel
# =============================================================================
def emblem_axes(ico5):
    e = [v for v in ico5 if 0.3 < v[2] < 0.6 and v[1] < -0.8][0]
    up = nrm(np.array([0, 0, 1.0]) - e[2] * e)
    right = nrm(np.cross(up, e))
    return e, up, right


def plate_on_sphere(outline, r0, h0, h1, chamfer, rings, frame, c, rref):
    """Closed plate whose top/bottom follow the sphere. outline: (M,2) metres
    in the gnomonic tangent plane (star shaped about the origin)."""
    e, up, right = frame
    O = np.asarray(outline, float)
    M_ = len(O)
    rin = np.min(np.linalg.norm(O, axis=1))
    s_top = max(0.2, 1.0 - chamfer / rin)

    def mp(xy, h):
        d = nrm(e * rref + xy[..., :1] * right + xy[..., 1:2] * up)
        return c + d * (r0 + h)

    verts, faces = [], []
    verts.append(mp(np.zeros(2), h1))                     # 0 top centre
    top_rings = []
    for k in range(1, rings + 1):
        s = s_top * k / rings
        base = len(verts)
        verts.extend(list(mp(O * s, h1)))
        top_rings.append(base)
    base = len(verts)
    verts.extend(list(mp(O, h1 - chamfer)))               # chamfer ring
    ch_ring = base
    base = len(verts)
    verts.extend(list(mp(O, h0)))                         # bottom outer ring
    bo_ring = base
    bot_rings = []
    for k in range(rings, 0, -1):
        s = s_top * k / rings
        base = len(verts)
        verts.extend(list(mp(O * s, h0)))
        bot_rings.append(base)
    verts.append(mp(np.zeros(2), h0))
    bc = len(verts) - 1

    def ringq(a, b):
        for j in range(M_):
            j2 = (j + 1) % M_
            faces.append((a + j, a + j2, b + j2, b + j))

    for j in range(M_):
        faces.append((0, top_rings[0] + (j + 1) % M_, top_rings[0] + j))
    for k in range(len(top_rings) - 1):
        ringq(top_rings[k], top_rings[k + 1])
    ringq(top_rings[-1], ch_ring)
    ringq(ch_ring, bo_ring)
    ringq(bo_ring, bot_rings[0])
    for k in range(len(bot_rings) - 1):
        ringq(bot_rings[k], bot_rings[k + 1])
    for j in range(M_):
        faces.append((bc, bot_rings[-1] + j, bot_rings[-1] + (j + 1) % M_))
    return np.array(verts), faces


def rounded_polygon(corners, radius, seg=6):
    P = np.asarray(corners, float)
    n = len(P)
    out = []
    for i in range(n):
        a, b, cc = P[i - 1], P[i], P[(i + 1) % n]
        d1, d2 = nrm(a - b), nrm(cc - b)
        ang = math.acos(np.clip(d1 @ d2, -1, 1))
        dist = radius / math.tan(ang / 2)
        p1, p2 = b + d1 * dist, b + d2 * dist
        bis = nrm(d1 + d2)
        ctr = b + bis * (radius / math.sin(ang / 2))
        a1 = math.atan2(*(p1 - ctr)[::-1])
        a2 = math.atan2(*(p2 - ctr)[::-1])
        da = (a2 - a1 + math.pi) % (2 * math.pi) - math.pi
        for t in np.linspace(0, 1, seg):
            aa = a1 + da * t
            out.append(ctr + radius * np.array([math.cos(aa), math.sin(aa)]))
    return np.array(out)


def resample_closed(P, n):
    P = np.asarray(P, float)
    Q = np.vstack([P, P[:1]])
    s = arc_length(Q)
    t = np.linspace(0, s[-1], n, endpoint=False)
    return interp_rows(t, s, Q)


def offset_closed(P, d):
    """Offset a closed 2D polyline outward by d."""
    P = np.asarray(P, float)
    area = 0.5 * np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])
    T = nrm(np.roll(P, -1, 0) - np.roll(P, 1, 0))
    out_n = np.stack([T[:, 1], -T[:, 0]], 1) if area > 0 else np.stack([-T[:, 1], T[:, 0]], 1)
    return P + out_n * d


def build_emblem(M, ico5, colls_plate, colls_parts):
    """Black-enamel bear head (RPL emblem as read from the reference photo)
    on a silver bezel plate, centred on the front pentagram of the crown and
    seated on top of the woven ribbons (~32 x 32 mm, 0.14 of the ball
    diameter as measured on the photo)."""
    c = C.BALL_C
    frame = emblem_axes(ico5)
    rref = C.BALL_R
    mm = 0.001
    # black bear head = the pentagonal opening of the crown (flat top, point
    # down) with rounded ears on the two upper corners, as on the trophy
    ap_band = rref * math.tan(math.radians(10.8123)) - rref * math.radians(C.BAND_HW_DEG)
    ap = ap_band + C.EMB_OVERLAP
    rho = ap / math.cos(math.radians(36))
    corners = [(rho * math.cos(math.radians(a)), rho * math.sin(math.radians(a)))
               for a in (-90, -18, 54, 126, 198)]
    head = resample_closed(rounded_polygon(corners, 2.4 * mm, 10), 200)
    th_ = np.degrees(np.arctan2(head[:, 1], head[:, 0]))
    bump = sum(1.5 * mm * np.exp(-(((th_ - a0 + 180) % 360 - 180) / 9.0) ** 2) for a0 in (52.0, 128.0))
    head = head * ((np.linalg.norm(head, axis=1) + bump) / np.linalg.norm(head, axis=1))[:, None]
    head = resample_closed(head, 200)
    ES = ap / (14.0 * mm)               # feature scale (designed for a 14 mm apothem)
    plate = resample_closed(offset_closed(head, 0.0013), 200)
    r0 = C.BALL_R + C.BAND_WEAVE + C.BAND_T / 2 + 0.0006
    th = 0.0018
    objs = []
    v, f = plate_on_sphere(plate, r0, 0.0, th, 0.0004, 9, frame, c, rref)
    objs.append(make_object("Emblem_Plate", v, f, box_uvs(v, f), M["silver"], 35, colls_plate))
    h_e0 = th + 0.00002
    v, f = plate_on_sphere(head, r0, h_e0, h_e0 + 0.0003, 0.00012, 8, frame, c, rref)
    objs.append(make_object("Emblem_BearHead_Enamel", v, f, box_uvs(v, f), M["black"], 35, colls_parts))
    h_w0 = h_e0 + 0.0003 + 0.00002

    def shifted_frame(offset):
        e, up, right = frame
        d = nrm(e * rref + offset[0] * right + offset[1] * up)
        up2 = nrm(up - (up @ d) * d)
        right2 = nrm(np.cross(up2, d))
        return d, up2, right2

    t = np.linspace(0, 2 * math.pi, 72, endpoint=False)
    muz = np.stack([4.7 * np.cos(t) * (1 - 0.10 * np.sin(t)), 6.6 * np.sin(t)], 1) * mm * ES
    v, f = plate_on_sphere(muz, r0, h_w0, h_w0 + 0.00025, 0.0001, 5,
                           shifted_frame(np.array([0, -4.4]) * mm * ES), c, rref)
    objs.append(make_object("Emblem_BearMuzzle", v, f, box_uvs(v, f), M["white"], 35, colls_parts))
    for side, nm in ((-1, "L"), (1, "R")):
        eye = np.stack([np.cos(t), np.sin(t)], 1) * 1.55 * mm * ES
        v, f = plate_on_sphere(eye, r0, h_w0, h_w0 + 0.00025, 0.0001, 4,
                               shifted_frame(np.array([6.1 * side, 4.3]) * mm * ES), c, rref)
        objs.append(make_object("Emblem_BearEye_" + nm, v, f, box_uvs(v, f), M["white"], 35, colls_parts))
    nose = resample_closed(rounded_polygon([(-2.6, 1.0), (2.6, 1.0), (0, -1.9)], 0.8, 8), 60) * mm * ES
    h_n0 = h_w0 + 0.00025 + 0.00002
    v, f = plate_on_sphere(nose, r0, h_n0, h_n0 + 0.00025, 0.0001, 4,
                           shifted_frame(np.array([0, -0.4]) * mm * ES), c, rref)
    objs.append(make_object("Emblem_BearNose_Enamel", v, f, box_uvs(v, f), M["black"], 35, colls_parts))
    return objs


# =============================================================================
#  STEM: woven silver hyperboloid ribbons that wrap the lower ball
# =============================================================================
def hyper_pts(theta, s, z, a, k, z0):
    d = np.asarray(z, float) - z0
    return np.stack([a * np.cos(theta) - s * k * d * np.sin(theta),
                     a * np.sin(theta) + s * k * d * np.cos(theta), np.asarray(z, float)], 1)


def hyper_normals(P, k, z0):
    return nrm(np.stack([P[:, 0], P[:, 1], -k * k * (P[:, 2] - z0)], 1))


def stem_lines():
    a, k, z0 = C.STEM_A, C.STEM_K, C.STEM_Z0
    df = C.STEM_FOOT_Z - z0
    lines = []
    phase = math.radians(C.TIERS[-1][3])
    for fam, s, off in (("A", 1, 0.0), ("B", -1, 30.0)):
        for i in range(6):
            foot = phase + math.radians(60 * i + off)
            theta = foot - s * math.atan2(k * df, a)
            lines.append(dict(name="Stem_SilverRibbon_%s%d" % (fam, i + 1), s=s, theta=theta))
    return lines


def build_stem(M, colls):
    a, k, z0 = C.STEM_A, C.STEM_K, C.STEM_Z0
    c = C.BALL_C
    lines = stem_lines()
    # --- analytic crossing heights between the two families ---
    levels = []
    for la in lines:
        if la["s"] != 1:
            continue
        for lb in lines:
            if lb["s"] != -1:
                continue
            d = (a / k) * math.tan(((lb["theta"] - la["theta"]) / 2.0 + math.pi / 2) % math.pi - math.pi / 2)
            la.setdefault("cz", []).append(z0 + d)
            lb.setdefault("cz", []).append(z0 + d)
            levels.append(z0 + d)
    # pass 1: un-woven centre lines (straight rulings wrapped onto the ball)
    for ln in lines:
        zs = np.linspace(C.STEM_FOOT_Z, 0.9, 6000)
        L = hyper_pts(ln["theta"], ln["s"], zs, a, k, z0)
        rel = L - c
        d = np.linalg.norm(rel, axis=1)
        d2 = smax(d, C.HUG_R, C.HUG_BLEND)
        H = c + rel / d[:, None] * d2[:, None]
        nh = hyper_normals(L, k, z0)
        ns = rel / d[:, None]
        wgt = smoothstep(C.HUG_R + C.HUG_BLEND, C.HUG_R - 0.25 * C.HUG_BLEND, d)
        Ns = nrm((1 - wgt)[:, None] * nh + wgt[:, None] * ns)
        lat = np.degrees(np.arcsin((H[:, 2] - c[2]) / np.linalg.norm(H - c, axis=1)))
        iend = int(np.argmax(lat >= C.HUG_LAT_END))
        ln["H"], ln["Ns"], ln["zl"], ln["wg"] = H[:iend + 1], Ns[:iend + 1], zs[:iend + 1], wgt[:iend + 1]
        ln["sl"] = arc_length(ln["H"])
        ln["Tl"] = tangents(ln["H"])

    def width_at(ln, z):
        wz = C.STEM_W_WAIST + (C.STEM_W_FOOT - C.STEM_W_WAIST) * min(1.0, ((z - z0) / 0.18) ** 2)
        wg = float(np.interp(z, ln["zl"], ln["wg"]))
        return wz * (1 - wg) + C.STEM_W_BALL * wg

    # pass 2: crossing zones measured numerically on the real (bent) strips
    def strip_pts(ln, step=0.0015, nac=9):
        sl = ln["sl"]
        ss = np.arange(0, sl[-1], step)
        Pc = interp_rows(ss, sl, ln["H"])
        Nc = nrm(interp_rows(ss, sl, ln["Ns"]))
        Tc = tangents(Pc)
        Bc = nrm(np.cross(Tc, Nc))
        zc_ = np.interp(ss, sl, ln["zl"])
        Wc = np.array([width_at(ln, z) for z in zc_])
        lat = np.linspace(-0.5, 0.5, nac)
        pts = Pc[:, None, :] + (Wc[:, None] * lat[None, :])[..., None] * Bc[:, None, :]
        return pts.reshape(-1, 3), np.repeat(zc_, nac)

    for ln in lines:
        ln["zones"] = []
        ln["sp"], ln["sz"] = strip_pts(ln)
    for la in [q for q in lines if q["s"] == 1]:
        for lb in [q for q in lines if q["s"] == -1]:
            dd = (a / k) * math.tan(((lb["theta"] - la["theta"]) / 2.0 + math.pi / 2) % math.pi - math.pi / 2)
            zc = z0 + dd
            pa, pb = la["sp"], lb["sp"]
            # bounding-box prefilter
            lo = np.maximum(pa.min(0), pb.min(0)) - 0.003
            hi = np.minimum(pa.max(0), pb.max(0)) + 0.003
            if np.any(lo > hi):
                continue
            ma = np.all((pa > lo) & (pa < hi), 1)
            mb = np.all((pb > lo) & (pb < hi), 1)
            if not ma.any() or not mb.any():
                continue
            A_, B_ = pa[ma], pb[mb]
            near_a = np.zeros(len(A_), bool)
            near_b = np.zeros(len(B_), bool)
            for st in range(0, len(A_), 2000):
                dmat = np.linalg.norm(A_[st:st + 2000, None, :] - B_[None, :, :], axis=2)
                hit = dmat < 0.0018
                near_a[st:st + 2000] |= hit.any(1)
                near_b |= hit.any(0)
            if not near_a.any():
                continue
            za, zb_ = la["sz"][ma][near_a], lb["sz"][mb][near_b]
            for q, zz in ((la, za), (lb, zb_)):
                sl_lo = np.interp(zz.min(), q["zl"], q["sl"]) - 0.003
                sl_hi = np.interp(zz.max(), q["zl"], q["sl"]) + 0.003
                q["zones"].append((zc, float(np.interp(sl_lo, q["sl"], q["zl"])),
                                   float(np.interp(sl_hi, q["sl"], q["zl"]))))

    objs = []
    for ln in lines:
        H, Ns, zl, wg = ln["H"], ln["Ns"], ln["zl"], ln["wg"]
        zones = sorted(ln["zones"])
        cz = [q[0] for q in zones]
        lv = sorted(set(round(z, 5) for z in levels))
        vals = []
        for z in cz:
            idx = int(np.argmin([abs(z - q) for q in lv]))
            over_a = (idx % 2 == 0)
            vals.append(1.0 if (over_a == (ln["s"] == 1)) else -1.0)
        g = plateau_profile(zl, cz, vals, None, warn=WEAVE_WARN,
                            bounds=([q[1] for q in zones], [q[2] for q in zones])) if cz else np.zeros_like(zl)
        ln["g"], ln["vals"], ln["zones_sorted"] = g, vals, zones
        STEM_DEBUG.append(ln)
        P = H + (g * C.STEM_WEAVE)[:, None] * Ns
        # resample by arc length, finer at the rounded tip
        s = arc_length(P)
        Ltot = s[-1]
        tip = C.STEM_W_BALL * 0.19
        sn = np.concatenate([np.arange(0, Ltot - tip, C.STEM_SPACING), np.linspace(Ltot - tip, Ltot, 9)])
        Pn = interp_rows(sn, s, P)
        Nn = nrm(interp_rows(sn, s, Ns))
        zn = np.interp(sn, s, zl)
        wn = np.interp(sn, s, wg)
        w_stem = C.STEM_W_WAIST + (C.STEM_W_FOOT - C.STEM_W_WAIST) * np.clip(((zn - z0) / 0.18) ** 2, 0, 1)
        W = w_stem * (1 - wn) + C.STEM_W_BALL * wn
        W = W * (1.0 - 0.62 * smoothstep(Ltot - 0.045, Ltot - 0.003, sn))
        W = np.minimum(W, tip_width(sn, Ltot, W, tip))
        gn = np.interp(sn, s, g)
        Ln = hyper_pts(ln["theta"], ln["s"], zn, a, k, z0)
        D = nrm(np.array([-ln["s"] * k * math.sin(ln["theta"]), ln["s"] * k * math.cos(ln["theta"]), 1.0]))

        def ring_fn(i, prof, Ln=Ln, D=D, gn=gn):
            # cross-section laid on the carrier surface (hyperboloid wrapped onto
            # the ball), then offset along its normal -> conforming, woven strips
            L0 = Ln[i]
            Nh = hyper_normals(L0[None], k, z0)[0]
            Bh = nrm(np.cross(D, Nh))
            dL = np.linalg.norm(L0 - c)
            scale = dL / float(smax(dL, C.HUG_R, C.HUG_BLEND))
            q = L0[None, :] + (prof[:, :1] * scale) * Bh[None, :]
            rt = np.sqrt(a * a + (k * (q[:, 2] - z0)) ** 2)
            q[:, :2] *= (rt / np.linalg.norm(q[:, :2], axis=1))[:, None]
            rel = q - c
            dq = np.linalg.norm(rel, axis=1)
            pp = c + rel / dq[:, None] * smax(dq, C.HUG_R, C.HUG_BLEND)[:, None]
            wq = smoothstep(C.HUG_R + C.HUG_BLEND, C.HUG_R - 0.25 * C.HUG_BLEND, dq)
            Nq = nrm((1 - wq)[:, None] * hyper_normals(q, k, z0) + wq[:, None] * rel / dq[:, None])
            return pp + (gn[i] * C.STEM_WEAVE + prof[:, 1:]) * Nq

        verts, faces, uvs = sweep(Pn, Nn, W, C.STEM_T, ring_fn=ring_fn,
                                  start_cut=((0, 0, C.STEM_FOOT_Z), (0, 0, 1.0)))
        objs.append(make_object(ln["name"], verts, faces, uvs, M["silver"], colls=colls))
    return objs


# =============================================================================
#  GOLD: twisted ribbons -> neck -> woven inner cage
# =============================================================================
def build_gold(M, colls_stem, colls_crown):
    c = C.BALL_C
    s = -1
    a = C.GOLD_NECK_A
    zn = c[2] - C.BALL_R                       # neck at the bottom pole
    df = C.GOLD_FOOT_Z - zn
    kg = math.sqrt(C.GOLD_FOOT_R ** 2 - a * a) / abs(df)
    phase = math.radians(C.TIERS[-1][3])
    chi = math.radians(C.GOLD_HEADING)
    lat1 = math.radians(C.GOLD_S1_LAT)
    ribbons = []
    for i in range(6):
        foot = phase + math.radians(60 * i + 15)
        theta = foot - s * math.atan2(kg * df, a)
        zs = np.linspace(C.GOLD_FOOT_Z, zn + 0.004, 900)
        L1 = hyper_pts(theta, s, zs, a, kg, zn)
        D0 = nrm(np.array([-s * kg * math.sin(theta), s * kg * math.cos(theta), 1.0]))
        az1 = theta + s * math.radians(C.GOLD_AZ_ADV)
        S1d = np.array([math.cos(lat1) * math.cos(az1), math.cos(lat1) * math.sin(az1), math.sin(lat1)])
        north = np.array([-math.sin(lat1) * math.cos(az1), -math.sin(lat1) * math.sin(az1), math.cos(lat1)])
        east = np.array([-math.sin(az1), math.cos(az1), 0.0])
        h = nrm(math.cos(chi) * north + s * math.sin(chi) * east)
        ribbons.append(dict(theta=theta, L1=L1, D0=D0, S1d=S1d, h=h, n=nrm(np.cross(S1d, h))))
    # arc extents: up to the apex plus GOLD_ARC_OVER
    for r in ribbons:
        phi_apex = math.atan2(r["h"][2], r["S1d"][2])
        r["phi_end"] = phi_apex + math.radians(C.GOLD_ARC_OVER)
    # weave on the cage (parity rule on full circles, applied to arc crossings)
    normals = np.array([r["n"] for r in ribbons])

    def parity(q):
        return int(np.sum(normals @ q > 0)) % 2

    for r in ribbons:
        r["cr"] = []

    def arc_phi(r, x):
        return math.atan2(x @ r["h"], x @ r["S1d"]) % (2 * math.pi)

    for i in range(6):
        for j in range(i + 1, 6):
            x0 = nrm(np.cross(normals[i], normals[j]))
            for x in (x0, -x0):
                pi_, pj_ = arc_phi(ribbons[i], x), arc_phi(ribbons[j], x)
                if 0.02 < pi_ < ribbons[i]["phi_end"] - 0.02 and 0.02 < pj_ < ribbons[j]["phi_end"] - 0.02:
                    res = {}
                    for aa in (i, j):
                        d = np.cross(normals[aa], x)
                        q = nrm(x + 1e-3 * d + 1e-6 * normals[aa])
                        res[aa] = 1 if parity(q) == 0 else -1
                    ca = float(normals[i] @ normals[j])
                    sa = float(np.linalg.norm(np.cross(normals[i], normals[j])))
                    hz = overlap_half_length(C.GOLD_W_CAGE, ca, sa, 0.0025) / C.GOLD_R
                    ribbons[i]["cr"].append((pi_, res[i], hz))
                    ribbons[j]["cr"].append((pj_, res[j], hz))
    objs = []
    for i, r in enumerate(ribbons):
        N0 = r["L1"][-1]
        S1 = c + C.GOLD_R * r["S1d"]
        Lh = np.linalg.norm(S1 - N0) * 1.25
        t = np.linspace(0, 1, 300)[:, None]
        h00, h10, h01, h11 = 2 * t ** 3 - 3 * t ** 2 + 1, t ** 3 - 2 * t ** 2 + t, -2 * t ** 3 + 3 * t ** 2, t ** 3 - t ** 2
        Hm = h00 * N0 + h10 * (r["D0"] * Lh) + h01 * S1 + h11 * (r["h"] * Lh * 0.9)
        phis = np.linspace(0, r["phi_end"], 900)
        cr = sorted(r["cr"])
        if cr:
            g = plateau_profile(phis, [q[0] for q in cr], [q[1] for q in cr], [q[2] for q in cr],
                                lead=0.0, warn=WEAVE_WARN)
        else:
            g = np.zeros_like(phis)
        radial = np.cos(phis)[:, None] * r["S1d"] + np.sin(phis)[:, None] * r["h"]
        A = c + radial * (C.GOLD_R + g * C.GOLD_WEAVE)[:, None]
        P = np.vstack([r["L1"], Hm[1:], A[1:]])
        region = np.concatenate([np.zeros(len(r["L1"])), np.ones(len(Hm) - 1), 2 * np.ones(len(A) - 1)])
        s_ = arc_length(P)
        s_neck = s_[len(r["L1"]) - 1]
        s_s1 = s_[len(r["L1"]) + len(Hm) - 2]
        Ltot = s_[-1]
        tip = C.GOLD_W_CAGE * 0.5
        sn = np.concatenate([np.arange(0, Ltot - tip, C.GOLD_SPACING), np.linspace(Ltot - tip, Ltot, 9)])
        Pn = interp_rows(sn, s_, P)
        Tn = tangents(Pn)
        # frames + twist
        U = rmf(Pn, Tn, hyper_normals(Pn[:1], kg, zn)[0])
        V = np.cross(Tn, U)
        ang = np.full(len(Pn), np.nan)
        stem_m = sn <= s_neck
        cage_m = sn >= s_s1
        nh = hyper_normals(Pn, kg, zn)
        tw = math.radians(90.0) * smoothstep(0.0, s_neck, sn)
        nd = rotate_about(nh, Tn, tw)
        ang[stem_m] = np.arctan2(np.sum(nd * V, 1), np.sum(nd * U, 1))[stem_m]
        nsph = nrm(Pn - c)
        ang_c = np.arctan2(np.sum(nsph * V, 1), np.sum(nsph * U, 1))
        a_st = np.unwrap(2 * ang[stem_m]) / 2
        a_cg = np.unwrap(2 * ang_c[cage_m]) / 2
        a0, a1 = a_st[-1], a_cg[0]
        a1n = a1 + math.pi * round((a0 - a1) / math.pi)
        a_cg += (a1n - a1)
        tr = ~stem_m & ~cage_m
        u = smoothstep(s_neck, s_s1, sn[tr])
        full = np.empty(len(Pn))
        full[stem_m] = a_st
        full[cage_m] = a_cg
        full[tr] = a0 + (a1n - a0) * u
        Nn = np.cos(full)[:, None] * U + np.sin(full)[:, None] * V
        # widths: foot -> narrow neck -> wide cage ribbon, round tip
        W = np.where(sn <= s_neck,
                     C.GOLD_W_FOOT + (C.GOLD_W_NECK - C.GOLD_W_FOOT) * smoothstep(0.55 * s_neck, s_neck, sn),
                     C.GOLD_W_NECK + (C.GOLD_W_CAGE - C.GOLD_W_NECK) * smoothstep(s_neck + 0.004, s_s1, sn))
        W = np.minimum(W, tip_width(sn, Ltot, W, tip))
        # split at the neck: stem part and crown part (shared ring)
        k_split = int(np.argmin(np.abs(sn - (s_neck + 0.002))))
        for part, sl, colls, nm in (("stem", slice(0, k_split + 1), colls_stem, "Stem_GoldRibbon_%02d"),
                                    ("crown", slice(k_split, len(Pn)), colls_crown, "Crown_GoldRibbon_%02d")):
            Bn = nrm(np.cross(Tn, Nn))
            wconf = smoothstep(s_neck + 0.01, s_s1, sn)

            def ring_fn(ii, prof, sl=sl, Bn=Bn, wconf=wconf):
                i = sl.start + ii
                flat = Pn[i] + prof[:, :1] * Bn[i] + prof[:, 1:] * Nn[i]
                if wconf[i] <= 0:
                    return flat
                q = Pn[i] + prof[:, :1] * Bn[i]
                rr = np.linalg.norm(Pn[i] - c)
                conf = c + nrm(q - c) * (rr + prof[:, 1:] * float(Nn[i] @ nrm(Pn[i] - c)))
                return flat * (1 - wconf[i]) + conf * wconf[i]

            verts, faces, uvs = sweep(Pn[sl], Nn[sl], W[sl], C.GOLD_T, T=Tn[sl], ring_fn=ring_fn,
                                      start_cut=((0, 0, C.GOLD_FOOT_Z), (0, 0, 1.0)) if part == "stem" else None)
            objs.append(make_object(nm % (i + 1), verts, faces, uvs, M["gold"], colls=colls))
    return objs


# =============================================================================
#  BASE: stacked chamfered hexagonal tiers, plaques, gold collar
# =============================================================================
def hex_prism(R, z0, z1, rot_deg, bevel, segs=3):
    bm = bmesh.new()
    pts = [(R * math.cos(math.radians(rot_deg + 60 * i)), R * math.sin(math.radians(rot_deg + 60 * i)))
           for i in range(6)]
    bot = [bm.verts.new((x, y, z0)) for x, y in pts]
    top = [bm.verts.new((x, y, z1)) for x, y in pts]
    bm.faces.new(list(reversed(bot)))
    bm.faces.new(top)
    for i in range(6):
        j = (i + 1) % 6
        bm.faces.new((bot[i], bot[j], top[j], top[i]))
    if bevel > 0:
        bmesh.ops.bevel(bm, geom=list(bm.edges), offset=bevel, offset_type='OFFSET',
                        profile_type='SUPERELLIPSE', segments=segs, profile=0.5,
                        affect='EDGES', clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    v, f = bm_to_arrays(bm)
    bm.free()
    return v, f


def hex_ring(Ro, Ri, z0, z1, rot_deg, bevel):
    bm = bmesh.new()
    vs = {}
    for ring, R in (("o", Ro), ("i", Ri)):
        for lvl, z in (("b", z0), ("t", z1)):
            vs[ring + lvl] = [bm.verts.new((R * math.cos(math.radians(rot_deg + 60 * i)),
                                            R * math.sin(math.radians(rot_deg + 60 * i)), z)) for i in range(6)]
    for i in range(6):
        j = (i + 1) % 6
        bm.faces.new((vs["ob"][i], vs["ob"][j], vs["ot"][j], vs["ot"][i]))
        bm.faces.new((vs["ib"][j], vs["ib"][i], vs["it"][i], vs["it"][j]))
        bm.faces.new((vs["ot"][i], vs["ot"][j], vs["it"][j], vs["it"][i]))
        bm.faces.new((vs["ib"][i], vs["ib"][j], vs["ob"][j], vs["ob"][i]))
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=bevel, offset_type='OFFSET',
                    profile_type='SUPERELLIPSE', segments=3, profile=0.5, affect='EDGES', clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    v, f = bm_to_arrays(bm)
    bm.free()
    return v, f


def plaque(width, height, depth, bevel):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co.x *= width
        v.co.y *= depth
        v.co.z *= height
        v.co.y += depth / 2          # back face at y=0, front towards +y
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=bevel, offset_type='OFFSET',
                    profile_type='SUPERELLIPSE', segments=2, profile=0.5, affect='EDGES', clamp_overlap=True)
    return bm


def build_base(M, colls_base, colls_detail, colls_gold):
    objs = []
    for t, (R, z0, z1, rot) in enumerate(C.TIERS):
        v, f = hex_prism(R, z0, z1, rot, C.TIER_BEVEL)
        objs.append(make_object("Base_Tier_%d" % (t + 1), v, f, box_uvs(v, f), M["silver"], 30, colls_base))
        if t < len(C.TIERS) - 1:
            Rn, zn0 = C.TIERS[t + 1][0], C.TIERS[t + 1][1]
            Rg = min(R, Rn) - 0.0030
            v, f = hex_prism(Rg, z1 + 0.00002, zn0 - 0.00002, (rot + C.TIERS[t + 1][3]) / 2, 0.0)
            objs.append(make_object("Base_Groove_%d" % (t + 1), v, f, box_uvs(v, f), M["silver"], 30, colls_base))
    # plaques on the six faces of the three lower tiers
    for t, (R, z0, z1, rot) in enumerate(C.TIERS[:3]):
        side = R
        apo = R * math.cos(math.radians(30))
        pw, ph = 0.70 * side, 0.56 * (z1 - z0)
        for fidx in range(6):
            ang = math.radians(rot + 30 + 60 * fidx)
            bm = plaque(pw, ph, 0.0008, 0.00028)
            # local +y is the outward face normal
            mtx = Matrix.Translation((apo * math.cos(ang), apo * math.sin(ang), (z0 + z1) / 2)) @ \
                Matrix.Rotation(ang - math.pi / 2, 4, 'Z') @ Matrix.Translation((0, 0.00002, 0))
            bm.transform(mtx)
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            v, f = bm_to_arrays(bm)
            bm.free()
            objs.append(make_object("Base_Plaque_T%d_F%d" % (t + 1, fidx + 1), v, f, box_uvs(v, f),
                                    M["silver_satin"], 30, colls_detail))
    Ro, Ri, z0, z1 = C.COLLAR
    v, f = hex_ring(Ro, Ri, z0 + 0.00002, z1, C.TIERS[-1][3], 0.0008)
    objs.append(make_object("Base_GoldCollar", v, f, box_uvs(v, f), M["gold"], 30, colls_detail + colls_gold))
    return objs


# =============================================================================
#  SCENE ORGANISATION
# =============================================================================
def reset_data():
    for coll in (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.lights,
                 bpy.data.cameras, bpy.data.collections, bpy.data.worlds, bpy.data.images):
        for item in list(coll):
            coll.remove(item)
    for sc in list(bpy.data.scenes)[1:]:
        bpy.data.scenes.remove(sc)


def build_model(out_dir=None, tex_dir=None):
    t0 = time.time()
    scn = bpy.data.scenes[0]
    scn.name = "RPL_Trophy"
    scn.unit_settings.system = 'METRIC'
    scn.unit_settings.scale_length = 1.0
    root_coll = bpy.data.collections.new(TROPHY_COLL)
    scn.collection.children.link(root_coll)
    cl = {}
    for nm in COLL_NAMES:
        cl[nm] = bpy.data.collections.new(nm)
        root_coll.children.link(cl[nm])
    M = make_materials(tex_dir)
    objs = []
    bands, (R, ico5, tri3, normals) = build_crown_bands(M, [cl["Crown"], cl["Silver Structure"]])
    objs += bands
    objs += build_emblem(M, ico5, [cl["Emblem"], cl["Silver Structure"]], [cl["Emblem"]])
    objs += build_stem(M, [cl["Stem"], cl["Silver Structure"]])
    objs += build_gold(M, [cl["Stem"], cl["Gold Structure"]], [cl["Crown"], cl["Gold Structure"]])
    objs += build_base(M, [cl["Base"], cl["Silver Structure"]], [cl["Details"]], [cl["Gold Structure"]])
    # Plaques are silver too
    for o in objs:
        if o.name.startswith("Base_Plaque"):
            cl["Silver Structure"].objects.link(o)
    root = bpy.data.objects.new("RPL_Trophy_Root", None)
    root.empty_display_type = 'PLAIN_AXES'
    root.empty_display_size = 0.15
    root_coll.objects.link(root)
    for o in objs:
        o.parent = root
    # simple neutral world for the modelling scene
    w = bpy.data.worlds.new("Model_World")
    w.use_nodes = True
    w.node_tree.nodes["Background"].inputs["Color"].default_value = (0.35, 0.35, 0.37, 1)
    w.node_tree.nodes["Background"].inputs["Strength"].default_value = 1.0
    scn.world = w
    print("[RPL] model built: %d objects in %.1fs" % (len(objs), time.time() - t0))
    return root_coll, root, objs, M


# =============================================================================
#  PRESENTATION SCENE
# =============================================================================
def look_at(obj, target):
    d = Vector(target) - obj.location
    obj.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()


def build_presentation(root_coll, hdri=None):
    scn = bpy.data.scenes.new("Presentation")
    scn.collection.children.link(root_coll)
    studio = bpy.data.collections.new("Studio")
    scn.collection.children.link(studio)
    # cyclorama (floor sweeping into a wall)
    prof = []
    for y in np.linspace(-4.0, 1.3, 12):
        prof.append((y, 0.0))
    for a in np.linspace(0, math.pi / 2, 24)[1:]:
        prof.append((1.3 + 1.4 * math.sin(a), 1.4 - 1.4 * math.cos(a)))
    for z in np.linspace(1.4, 5.0, 6)[1:]:
        prof.append((2.7, z))
    xs = np.linspace(-5, 5, 21)
    verts = [(x, y, z) for x in xs for (y, z) in prof]
    npf = len(prof)
    faces = [(i * npf + j, (i + 1) * npf + j, (i + 1) * npf + j + 1, i * npf + j + 1)
             for i in range(len(xs) - 1) for j in range(npf - 1)]
    bd_mat = make_dielectric("M_Studio_Backdrop", (0.80, 0.80, 0.81), 0.65)
    # product-photography trick: the sweep is light for the camera but reads as
    # a darker studio in reflections, which gives polished metal its contrast
    nt_b = bd_mat.node_tree
    bsdf_b = nt_b.nodes["Principled BSDF"]
    out_b = nt_b.nodes["Material Output"]
    dark = nt_b.nodes.new("ShaderNodeBsdfDiffuse")
    dark.inputs["Color"].default_value = (0.24, 0.24, 0.245, 1)
    lp = nt_b.nodes.new("ShaderNodeLightPath")
    mix = nt_b.nodes.new("ShaderNodeMixShader")
    nt_b.links.new(lp.outputs["Is Camera Ray"], mix.inputs["Fac"])
    nt_b.links.new(dark.outputs["BSDF"], mix.inputs[1])
    nt_b.links.new(bsdf_b.outputs["BSDF"], mix.inputs[2])
    nt_b.links.new(mix.outputs["Shader"], out_b.inputs["Surface"])
    cyc = make_object("Studio_Cyclorama", verts, faces, None, bd_mat, 80, [studio])

    def area(name, loc, target, size, size_y, power, color=(1, 1, 1)):
        ld = bpy.data.lights.new(name, 'AREA')
        ld.shape = 'RECTANGLE'
        ld.size, ld.size_y = size, size_y
        ld.energy = power
        ld.color = color
        o = bpy.data.objects.new(name, ld)
        o.location = Vector(loc)
        look_at(o, target)
        studio.objects.link(o)
        return o

    tgt = (0, 0, 0.33)
    LS = LIGHT_SCALE[0]
    area("Light_Key", (-1.5, -1.7, 1.55), tgt, 1.4, 1.8, 70 * LS, (1.0, 0.98, 0.95))
    area("Light_Fill", (1.9, -1.4, 0.75), tgt, 1.6, 1.6, 28 * LS, (0.95, 0.97, 1.0))
    area("Light_Rim_L", (-1.3, 1.3, 0.95), tgt, 0.35, 1.8, 45 * LS)
    area("Light_Rim_R", (1.3, 1.3, 0.95), tgt, 0.35, 1.8, 45 * LS)
    area("Light_Top", (0.0, -0.2, 2.3), (0, 0, 0.3), 1.4, 1.4, 40 * LS)
    area("Light_Front_Strip", (0.0, -2.4, 0.5), tgt, 1.8, 0.35, 14 * LS)
    bgl = area("Light_Backdrop", (0.0, 0.9, 2.6), (0, 2.6, 0.9), 2.5, 1.2, 260 * LS)
    bgl.visible_glossy = False
    # black flags: seen only in reflections, give the polished silver contrast
    flag_mat = make_dielectric("M_Studio_BlackFlag", (0.004, 0.004, 0.004), 0.9)
    for nm, x, y, rotz in (("Studio_Flag_L", -0.95, -0.55, 70), ("Studio_Flag_R", 0.95, -0.55, -70),
                           ("Studio_Flag_Back", 0.0, 1.05, 0)):
        fv = [(-0.45, 0, 0.0), (0.45, 0, 0.0), (0.45, 0, 1.6), (-0.45, 0, 1.6)]
        fo = make_object(nm, fv, [(0, 1, 2, 3)], None, flag_mat, 80, [studio])
        fo.location = Vector((x, y, 0.0)) + fo.location
        fo.rotation_euler = (0, 0, math.radians(rotz))
        fo.visible_camera = False
        fo.visible_shadow = False
        fo.visible_diffuse = False

    # world: studio HDRI for reflections (dim), else soft gradient
    w = bpy.data.worlds.new("Studio_World")
    w.use_nodes = True
    nt = w.node_tree
    bg = nt.nodes["Background"]
    if hdri and os.path.exists(hdri):
        env = nt.nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(hdri, check_existing=True)
        mp = nt.nodes.new("ShaderNodeMapping")
        tc = nt.nodes.new("ShaderNodeTexCoord")
        mp.inputs["Rotation"].default_value = (0, 0, math.radians(110))
        nt.links.new(tc.outputs["Generated"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], env.inputs["Vector"])
        nt.links.new(env.outputs["Color"], bg.inputs["Color"])
        bg.inputs["Strength"].default_value = 0.22
    else:
        bg.inputs["Color"].default_value = (0.6, 0.6, 0.62, 1)
        bg.inputs["Strength"].default_value = 0.6
    scn.world = w

    cams = {}

    def cam(name, loc, target, lens, ortho=None):
        cd = bpy.data.cameras.new(name)
        cd.lens = lens
        cd.sensor_width = 36
        cd.clip_start = 0.01
        cd.clip_end = 50
        if ortho:
            cd.type = 'ORTHO'
            cd.ortho_scale = ortho
        o = bpy.data.objects.new(name, cd)
        o.location = Vector(loc)
        look_at(o, target)
        studio.objects.link(o)
        cams[name] = o
        return o

    cam("CAM_Front", (0, -2.10, 0.47), (0, 0, 0.326), 85)
    cam("CAM_ThreeQuarter", (-1.25, -1.62, 0.78), (0, 0, 0.318), 85)
    cam("CAM_Top", (0, -0.0001, 1.42), (0, 0, 0.0), 85)
    cam("CAM_Crown", (-0.16, -0.78, 0.66), (0, 0, 0.525), 100)
    cam("CAM_Base", (-0.30, -0.80, 0.30), (0, 0, 0.085), 85)
    cam("CAM_Reference", (0, -1.75, 0.53), (0, 0, 0.335), 75)
    cam("CAM_CrownFront", (0, -0.72, 0.54), (0, 0, 0.525), 85)
    scn.camera = cams["CAM_ThreeQuarter"]

    r = scn.render
    r.engine = 'CYCLES'
    scn.cycles.device = 'CPU'
    scn.cycles.samples = 160
    scn.cycles.use_adaptive_sampling = True
    scn.cycles.adaptive_threshold = 0.012
    scn.cycles.use_denoising = True
    try:
        scn.cycles.denoiser = 'OPENIMAGEDENOISE'
    except Exception:
        pass
    scn.cycles.max_bounces = 14
    scn.cycles.glossy_bounces = 10
    scn.cycles.diffuse_bounces = 4
    scn.cycles.transmission_bounces = 2
    scn.cycles.caustics_reflective = False
    scn.cycles.caustics_refractive = False
    scn.cycles.blur_glossy = 0.5
    r.resolution_x, r.resolution_y = 1200, 1800
    r.resolution_percentage = 100
    r.image_settings.file_format = 'PNG'
    r.image_settings.color_mode = 'RGB'
    r.film_transparent = False
    try:
        scn.view_settings.view_transform = 'Khronos PBR Neutral'
    except Exception:
        pass
    scn.view_settings.exposure = -0.45
    return scn, cams


VIEW_DEFS = {
    # name: (camera, trophy z-rotation deg, resolution override)
    "front": ("CAM_Front", 0, None),
    "back": ("CAM_Front", 180, None),
    "left": ("CAM_Front", 90, None),
    "right": ("CAM_Front", -90, None),
    "three_quarter": ("CAM_ThreeQuarter", 0, None),
    "top": ("CAM_Top", 0, (1500, 1500)),
    "crown": ("CAM_Crown", 0, (1400, 1400)),
    "base": ("CAM_Base", 0, (1400, 1050)),
    "reference": ("CAM_Reference", 0, None),
    "crown_front": ("CAM_CrownFront", 0, (1200, 1200)),
}


def render_views(scn, cams, root, views, out_dir, samples, res):
    os.makedirs(out_dir, exist_ok=True)
    scn.cycles.samples = samples
    done = []
    for v in views:
        cam_name, rot, rres = VIEW_DEFS[v]
        scn.camera = cams[cam_name]
        root.rotation_euler = (0, 0, math.radians(rot))
        w, h = rres if rres else res
        scn.render.resolution_x, scn.render.resolution_y = w, h
        path = os.path.join(out_dir, "RPL_Trophy_%s.png" % v)
        scn.render.filepath = path
        t0 = time.time()
        bpy.ops.render.render(write_still=True, scene=scn.name)
        print("[RPL] rendered %s in %.1fs" % (v, time.time() - t0))
        done.append(path)
    root.rotation_euler = (0, 0, 0)
    return done


def render_turntable(scn, cams, root, frames, out_dir, samples=16, res=(540, 810)):
    tdir = os.path.join(out_dir, "turntable_frames")
    os.makedirs(tdir, exist_ok=True)
    scn.camera = cams["CAM_ThreeQuarter"]
    scn.cycles.samples = samples
    scn.render.resolution_x, scn.render.resolution_y = res
    for f in range(frames):
        root.rotation_euler = (0, 0, 2 * math.pi * f / frames)
        scn.render.filepath = os.path.join(tdir, "frame_%03d.png" % f)
        bpy.ops.render.render(write_still=True, scene=scn.name)
        print("[RPL] turntable frame %d/%d" % (f + 1, frames))
    root.rotation_euler = (0, 0, 0)
    mp4 = os.path.join(out_dir, "RPL_Trophy_turntable.mp4")
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", "24", "-i",
                        os.path.join(tdir, "frame_%03d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-crf", "18", mp4], check=True)
    except Exception as ex:
        print("[RPL] ffmpeg failed:", ex)
    return mp4


# =============================================================================
#  QA
# =============================================================================
EXPECTED_CONTACT = (("Stem_SilverRibbon", "Base_Tier_4"), ("Stem_GoldRibbon", "Base_GoldCollar"),
                    ("Stem_GoldRibbon_", "Crown_GoldRibbon_"))


def qa_report(objs):
    rep = {"objects": [], "overlaps": [], "expected_contacts": []}
    bpy.context.view_layer.update()          # make matrix_world current
    dg = bpy.context.evaluated_depsgraph_get()
    trees = {}
    tot_tris = 0
    for o in objs:
        me = o.data
        bm = bmesh.new()
        bm.from_mesh(me)
        nonman = sum(1 for e in bm.edges if len(e.link_faces) != 2)
        degen = sum(1 for f in bm.faces if f.calc_area() < 1e-12)
        vol = bm.calc_volume(signed=True)
        bm.free()
        me.calc_loop_triangles()
        tris = len(me.loop_triangles)
        tot_tris += tris
        rep["objects"].append(dict(name=o.name, tris=tris, non_manifold_edges=nonman,
                                   degenerate_faces=degen, signed_volume=vol))
        mw = o.matrix_world
        verts = [mw @ v.co for v in me.vertices]
        polys = [tuple(t.vertices) for t in me.loop_triangles]
        trees[o.name] = (BVHTree.FromPolygons(verts, polys, epsilon=0.0), o)
    names = list(trees)
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            ov = trees[a][0].overlap(trees[b][0])
            if ov:
                exp = any((a.startswith(p) and b.startswith(q)) or (b.startswith(p) and a.startswith(q))
                          for p, q in EXPECTED_CONTACT)
                if exp and "GoldRibbon_" in a and "GoldRibbon_" in b:
                    exp = a[-2:] == b[-2:]          # split joint of the same gold ribbon
                (rep["expected_contacts"] if exp else rep["overlaps"]).append((a, b, len(ov)))
    co = np.array([list(o.matrix_world @ Vector(c)) for o in objs for c in o.bound_box])
    rep["bbox_min"] = co.min(0).tolist()
    rep["bbox_max"] = co.max(0).tolist()
    rep["dimensions_m"] = (co.max(0) - co.min(0)).tolist()
    rep["total_triangles"] = tot_tris
    rep["bad_objects"] = [d["name"] for d in rep["objects"]
                          if d["non_manifold_edges"] or d["degenerate_faces"] or d["signed_volume"] <= 0]
    return rep


# =============================================================================
#  EXPORT
# =============================================================================
def select_trophy(root, objs):
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    root.select_set(True)
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = root


def export_all(out_dir, root, objs):
    select_trophy(root, objs)
    common = dict(use_selection=True, export_apply=True, export_yup=True, export_texcoords=True,
                  export_normals=True, export_tangents=True, export_materials='EXPORT', export_cameras=False,
                  export_lights=False, export_animations=False, export_extras=False)
    glb = os.path.join(out_dir, "RPL_Trophy.glb")
    gltf = os.path.join(out_dir, "RPL_Trophy.gltf")
    bpy.ops.export_scene.gltf(filepath=glb, export_format='GLB', **common)
    bpy.ops.export_scene.gltf(filepath=gltf, export_format='GLTF_SEPARATE',
                              export_texture_dir="gltf_textures", **common)
    return glb, gltf


def reimport_check(glb, n_expected):
    """Import the written GLB back into the current scene, inspect, then remove."""
    before = {k: set(getattr(bpy.data, k)) for k in ("objects", "meshes", "materials", "images")}
    bpy.ops.import_scene.gltf(filepath=glb)
    new = [o for o in bpy.data.objects if o not in before["objects"]]
    meshes = [o for o in new if o.type == 'MESH']
    mats = {}
    for o in meshes:
        for m in o.data.materials:
            b = m.node_tree.nodes.get("Principled BSDF") if m and m.use_nodes else None
            if b:
                mats[m.name] = dict(metallic=round(b.inputs["Metallic"].default_value, 3),
                                    roughness=round(b.inputs["Roughness"].default_value, 3),
                                    metallic_textured=b.inputs["Metallic"].is_linked,
                                    roughness_textured=b.inputs["Roughness"].is_linked,
                                    normal_mapped=b.inputs["Normal"].is_linked)
    co = np.array([list(o.matrix_world @ Vector(c)) for o in meshes for c in o.bound_box])
    tris = 0
    for o in meshes:
        o.data.calc_loop_triangles()
        tris += len(o.data.loop_triangles)
    res = dict(mesh_objects=len(meshes), expected=n_expected, materials=mats, triangles=tris,
               dimensions_m=np.round(co.max(0) - co.min(0), 5).tolist(),
               names_missing=sorted(set(n for n in [o.name for o in bpy.data.objects if o not in new
                                                     and o.type == 'MESH' and o.name.startswith(("Crown", "Stem", "Base", "Emblem"))]
                                     ) - set(o.name.split(".")[0] for o in meshes)))
    for o in new:
        bpy.data.objects.remove(o, do_unlink=True)
    for k in ("meshes", "materials", "images"):
        coll = getattr(bpy.data, k)
        for it in list(coll):
            if it not in before[k] and it.users == 0:
                coll.remove(it)
    return res


# =============================================================================
#  MAIN
# =============================================================================
def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
    p.add_argument("--out", default=here)
    p.add_argument("--no-export", action="store_true")
    p.add_argument("--qa", action="store_true")
    p.add_argument("--render", default="")
    p.add_argument("--turntable", type=int, default=0)
    p.add_argument("--samples", type=int, default=160)
    p.add_argument("--res", default="1200x1800")
    p.add_argument("--hdri", default="")
    p.add_argument("--render-dir", default="")
    p.add_argument("--light-scale", type=float, default=1.0)
    return p.parse_args(argv), bool(argv)


def main():
    args, headless_args = parse_args()
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    reset_data()
    tex_dir = os.path.join(out, "textures")
    LIGHT_SCALE[0] = args.light_scale
    root_coll, root, objs, M = build_model(out, tex_dir)
    pres, cams = build_presentation(root_coll, args.hdri or None)
    print("[RPL] weave conflicts (zones without free gap):", len(WEAVE_WARN))
    if args.qa:
        rep = qa_report(objs)
        with open(os.path.join(out, "qa_report.json"), "w") as fh:
            json.dump(rep, fh, indent=1)
        print("[RPL] QA: tris=%d overlaps=%d expected_contacts=%d bad=%s dims=%s" % (
            rep["total_triangles"], len(rep["overlaps"]), len(rep["expected_contacts"]),
            rep["bad_objects"], np.round(rep["dimensions_m"], 4).tolist()))
        for ov in rep["overlaps"][:40]:
            print("    overlap:", ov)
    if not args.no_export and headless_args:
        for img in bpy.data.images:
            if img.packed_file is None and img.source in ('FILE', 'GENERATED'):
                try:
                    img.pack()
                except Exception as ex:
                    print("[RPL] pack failed", img.name, ex)
        bpy.context.preferences.filepaths.save_version = 0      # no .blend1 backups
        bpy.ops.wm.save_as_mainfile(filepath=os.path.join(out, "RPL_Trophy.blend"), compress=True)
        print("[RPL] saved blend")
        glb, gltf = export_all(out, root, objs)
        chk = reimport_check(glb, len(objs))
        with open(os.path.join(out, "export_check.json"), "w") as fh:
            json.dump(chk, fh, indent=1)
        print("[RPL] export check:", json.dumps(chk)[:600])
    if args.render:
        views = list(VIEW_DEFS) if args.render == "all" else args.render.split(",")
        w, h = [int(x) for x in args.res.split("x")]
        rd = args.render_dir or os.path.join(out, "renders")
        render_views(pres, cams, root, views, rd, args.samples, (w, h))
    if args.turntable:
        render_turntable(pres, cams, root, args.turntable, args.render_dir or os.path.join(out, "renders"))


if __name__ == "__main__":
    main()
