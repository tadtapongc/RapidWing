"""Pure-NumPy structured watertight per-part and multi-region ASCII STL generator.

Zero OCCT / glibc dependency — deterministic and HPC-safe. Every generated mesh
is verified for 0 open edges, 0 non-manifold edges, 0 degenerate triangles, and
strictly positive outward signed volume before writing to disk.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from rapidwing.geometry.section import ensure_ccw, polygon_signed_area
from rapidwing.schema import WingGeometry


# Floor on OpenFOAM's surfaceCheck triangle quality for STLs sent to CFD. Near-collinear
# triangles (quality ~1e-16) make surfaceCheck report false self-intersections and RapidFOAM
# then marks the case unusable. Zipper-capped parts stay above ~1e-5; old ear-clipped caps
# reached 1e-13..1e-17. 1e-8 sits well clear of both and of float rounding noise (~1e-10).
MIN_TRIANGLE_QUALITY = 1e-8


@dataclass(frozen=True)
class MeshQualityReport:
    """Watertightness and geometric validity report for a triangle mesh.

    ``watertight`` is the topological check (closed, manifold, non-degenerate, positive
    volume). ``cfd_ready`` additionally requires ``min_triangle_quality >=
    MIN_TRIANGLE_QUALITY`` and is what per-part CFD STLs must pass.
    """

    name: str
    n_vertices: int
    n_triangles: int
    open_edges: int
    non_manifold_edges: int
    degenerate_triangles: int
    signed_volume: float
    bbox_min: tuple[float, float, float]
    bbox_max: tuple[float, float, float]
    watertight: bool
    min_triangle_quality: float = 1.0
    cfd_ready: bool = True


@dataclass
class TriMesh:
    """Indexed 3D triangle mesh (vertices in metres, triangles as int32 index triples)."""

    name: str
    vertices: np.ndarray   # (V, 3) float64
    triangles: np.ndarray  # (T, 3) int64


def _cross2(o: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    return float((a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]))


def _point_in_triangle_2d(
    p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray, eps: float = 1e-12
) -> bool:
    c1 = _cross2(a, b, p)
    c2 = _cross2(b, c, p)
    c3 = _cross2(c, a, p)
    return (c1 >= -eps) and (c2 >= -eps) and (c3 >= -eps)


def ear_clip_triangulate(poly_ccw: np.ndarray) -> np.ndarray:
    """Exact 2D ear-clipping triangulation for any simple (including concave) CCW polygon.

    Returns ``(N-2, 3)`` triangle vertex index array referencing ``poly_ccw`` directly
    (zero Steiner points added, guaranteeing exact boundary matching).
    """
    n = len(poly_ccw)
    if n < 3:
        raise ValueError(f"Polygon needs >= 3 vertices, got {n}")
    if n == 3:
        return np.array([[0, 1, 2]], dtype=np.int64)

    pts = np.asarray(poly_ccw, dtype=float)
    if polygon_signed_area(pts) < 0.0:
        raise ValueError("ear_clip_triangulate requires a CCW polygon")

    indices = list(range(n))
    tris: list[tuple[int, int, int]] = []

    # Vectorized ear-clipping (checks only remaining vertices via NumPy AABB + cross signs)
    x_all = pts[:, 0]
    y_all = pts[:, 1]

    max_passes = n * n + 10
    passes = 0

    while len(indices) > 3 and passes < max_passes:
        passes += 1
        ear_found = False
        m = len(indices)
        idx_arr = np.asarray(indices, dtype=np.int64)
        px = x_all[idx_arr]
        py = y_all[idx_arr]

        for k in range(m):
            i_prev = indices[(k - 1) % m]
            i_curr = indices[k]
            i_next = indices[(k + 1) % m]
            ax, ay = float(x_all[i_prev]), float(y_all[i_prev])
            bx, by = float(x_all[i_curr]), float(y_all[i_curr])
            cx, cy = float(x_all[i_next]), float(y_all[i_next])

            area2 = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
            if area2 <= 1e-15:
                continue  # reflex or collinear

            x_lo = min(ax, bx, cx) - 1e-12
            x_hi = max(ax, bx, cx) + 1e-12
            y_lo = min(ay, by, cy) - 1e-12
            y_hi = max(ay, by, cy) + 1e-12

            cand = (
                (idx_arr != i_prev)
                & (idx_arr != i_curr)
                & (idx_arr != i_next)
                & (px >= x_lo)
                & (px <= x_hi)
                & (py >= y_lo)
                & (py <= y_hi)
            )
            contains_other = False
            if np.any(cand):
                qx = px[cand]
                qy = py[cand]
                # Exclude exact duplicate bridge vertices
                not_dup = ~(
                    ((np.abs(qx - ax) < 1e-12) & (np.abs(qy - ay) < 1e-12))
                    | ((np.abs(qx - bx) < 1e-12) & (np.abs(qy - by) < 1e-12))
                    | ((np.abs(qx - cx) < 1e-12) & (np.abs(qy - cy) < 1e-12))
                )
                if np.any(not_dup):
                    qx = qx[not_dup]
                    qy = qy[not_dup]
                    c1 = (bx - ax) * (qy - ay) - (by - ay) * (qx - ax)
                    c2 = (cx - bx) * (qy - by) - (cy - by) * (qx - bx)
                    c3 = (ax - cx) * (qy - cy) - (ay - cy) * (qx - cx)
                    contains_other = bool(np.any((c1 >= -1e-12) & (c2 >= -1e-12) & (c3 >= -1e-12)))

            if not contains_other:
                tris.append((i_prev, i_curr, i_next))
                indices.pop(k)
                ear_found = True
                break

        if not ear_found:
            # Relax collinearity threshold once for nearly-collinear sliver ears
            best_k = None
            best_area = -1.0
            for k in range(m):
                i_prev = indices[(k - 1) % m]
                i_curr = indices[k]
                i_next = indices[(k + 1) % m]
                area2 = _cross2(pts[i_prev], pts[i_curr], pts[i_next])
                if area2 > best_area:
                    best_area = area2
                    best_k = k
            if best_k is None or best_area < -1e-10:
                raise RuntimeError("Ear-clipping failed: polygon may be self-intersecting")
            i_prev = indices[(best_k - 1) % m]
            i_curr = indices[best_k]
            i_next = indices[(best_k + 1) % m]
            if best_area > 1e-16:
                tris.append((i_prev, i_curr, i_next))
            indices.pop(best_k)

    if len(indices) == 3:
        a, b, c = pts[indices[0]], pts[indices[1]], pts[indices[2]]
        if _cross2(a, b, c) > 1e-16:
            tris.append((indices[0], indices[1], indices[2]))

    return np.asarray(tris, dtype=np.int64)


def triangle_quality(tri_pts: np.ndarray) -> np.ndarray:
    """OpenFOAM ``surfaceCheck`` triangle quality for ``(T, 3, D)`` points (equilateral=1, collapsed=0).

    ``quality = area / area_of_equilateral_inscribed_in_circumcircle``. Values near machine
    noise (``< ~1e-10``) mean numerically collinear vertices, which OpenFOAM's tolerance-based
    self-intersection test can misreport as intersections.
    """
    p = np.asarray(tri_pts, dtype=float)
    if p.shape[-1] == 2:
        p = np.concatenate([p, np.zeros(p.shape[:-1] + (1,))], axis=-1)
    a, b, c = p[:, 0], p[:, 1], p[:, 2]
    la = np.linalg.norm(b - c, axis=1)
    lb = np.linalg.norm(c - a, axis=1)
    lc = np.linalg.norm(a - b, axis=1)
    area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    circum_r = la * lb * lc / np.maximum(4.0 * area, 1e-300)
    return area / (np.pi * 0.413497 * circum_r**2 + 1e-300)


def _zipper_triangulate(poly_ccw: np.ndarray) -> np.ndarray | None:
    """Strip-triangulate a thin, airfoil-like CCW polygon between its two long chains.

    Splits the boundary at the two extreme vertices along the principal axis (LE and TE
    for an airfoil) and "zips" the two chains together, always taking the valid step with
    the better triangle. Unlike ear clipping, which fans out long near-collinear slivers on
    thin sections, every triangle spans the section's thickness.

    Returns ``None`` if the result is not a valid triangulation of the polygon (caller then
    falls back to ear clipping).
    """
    pts = np.asarray(poly_ccw, dtype=float)
    n = len(pts)
    if n < 4:
        return None
    centred = pts - pts.mean(axis=0)
    _, _, vt = np.linalg.svd(centred, full_matrices=False)
    order = np.argsort(centred @ vt[0])
    lows = [int(i) for i in order[:3]]
    highs = [int(i) for i in order[::-1][:3]]
    # Try the two extremes first, then nearby vertices and the reverse direction, so small
    # features at one end (e.g. a Gurney tab at the TE) don't defeat the strip.
    pairs = [(s, e) for s in lows for e in highs] + [(s, e) for s in highs for e in lows]
    for i_start, i_end in pairs:
        if i_start != i_end:
            out = _zip_between(pts, i_start, i_end)
            if out is not None:
                return out
    return None


def _zip_between(pts: np.ndarray, i_start: int, i_end: int) -> np.ndarray | None:
    """Zip the two boundary chains running from ``i_start`` to ``i_end``; ``None`` if invalid."""
    n = len(pts)
    # Chain A walks CCW (forward) and chain B walks CW (backward) from i_start to i_end.
    chain_a = [(i_start + k) % n for k in range((i_end - i_start) % n + 1)]
    chain_b = [(i_start - k) % n for k in range((i_start - i_end) % n + 1)]

    def _area2(i: int, j: int, k: int) -> float:
        return _cross2(pts[i], pts[j], pts[k])

    def _q(i: int, j: int, k: int) -> float:
        # Scalar version of ``triangle_quality`` (called once per zipper step; avoids NumPy overhead).
        (ax, ay), (bx, by), (cx, cy) = pts[i], pts[j], pts[k]
        area = 0.5 * abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax))
        if area <= 0.0:
            return 0.0
        la = math.hypot(bx - cx, by - cy)
        lb = math.hypot(cx - ax, cy - ay)
        lc = math.hypot(ax - bx, ay - by)
        circum_r = la * lb * lc / (4.0 * area)
        return area / (math.pi * 0.413497 * circum_r * circum_r)

    la, lb = len(chain_a), len(chain_b)
    if la < 2 or lb < 2 or la + lb < 5:
        return None

    # Both chains share i_start and i_end. Open with the ear at i_start, then advance one
    # chain per triangle; stop once the last triangle closes onto the shared i_end.
    first = (chain_b[1], i_start, chain_a[1])
    if _area2(*first) <= 0.0:
        return None
    tris: list[tuple[int, int, int]] = [first]
    ia = ib = 1
    while not ((ia == la - 1 and ib == lb - 2) or (ia == la - 2 and ib == lb - 1)):
        a, b = chain_a[ia], chain_b[ib]
        cand: list[tuple[float, str, tuple[int, int, int]]] = []
        # Never step both chains onto the shared end vertex (that triangle would be flat).
        if ia < la - 1 and not (ia == la - 2 and ib == lb - 1):
            t = (a, chain_a[ia + 1], b)
            if _area2(*t) > 0.0:
                cand.append((_q(*t), "a", t))
        if ib < lb - 1 and not (ib == lb - 2 and ia == la - 1):
            t = (chain_b[ib + 1], b, a)
            if _area2(*t) > 0.0:
                cand.append((_q(*t), "b", t))
        if not cand:
            return None
        _, step, tri = max(cand)
        tris.append(tri)
        if step == "a":
            ia += 1
        else:
            ib += 1

    out = np.asarray(tris, dtype=np.int64)
    if len(out) != n - 2:
        return None
    # Validity: positive, area-conserving, and no diagonal crossing the boundary.
    tri_area = 0.5 * np.sum(np.abs([_area2(*t) for t in out]))
    poly_area = polygon_signed_area(pts)
    if poly_area <= 0.0 or abs(tri_area - poly_area) > 1e-9 * poly_area:
        return None
    bnd = {(i, (i + 1) % n) for i in range(n)}
    diags = {
        (min(u, v), max(u, v))
        for t in out
        for u, v in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0]))
        if (u, v) not in bnd and (v, u) not in bnd
    }
    if diags:
        d = np.asarray(sorted(diags), dtype=np.int64)
        p1, p2 = pts[d[:, 0]][:, None, :], pts[d[:, 1]][:, None, :]
        e_i = np.arange(n)
        q1, q2 = pts[e_i][None, :, :], pts[(e_i + 1) % n][None, :, :]

        def _orient(o: np.ndarray, p: np.ndarray, q: np.ndarray) -> np.ndarray:
            return (p[..., 0] - o[..., 0]) * (q[..., 1] - o[..., 1]) - (p[..., 1] - o[..., 1]) * (
                q[..., 0] - o[..., 0]
            )

        o1, o2 = _orient(p1, p2, q1), _orient(p1, p2, q2)
        o3, o4 = _orient(q1, q2, p1), _orient(q1, q2, p2)
        shares = (d[:, 0:1] == e_i[None]) | (d[:, 0:1] == (e_i[None] + 1) % n) | (
            d[:, 1:2] == e_i[None]
        ) | (d[:, 1:2] == (e_i[None] + 1) % n)
        crossing = (o1 * o2 < 0.0) & (o3 * o4 < 0.0) & ~shares
        if bool(np.any(crossing)):
            return None
    return out


def triangulate_cap(poly_ccw: np.ndarray) -> np.ndarray:
    """Triangulate a planar end cap: zipper strip when valid, else exact ear clipping."""
    pts = np.asarray(poly_ccw, dtype=float)
    tris = _zipper_triangulate(pts)
    if tris is None:
        return ear_clip_triangulate(pts)
    return tris


def _segments_properly_intersect(
    p1: np.ndarray, p2: np.ndarray, p3: np.ndarray, p4: np.ndarray
) -> bool:
    """True if open segments (p1, p2) and (p3, p4) cross."""
    d1 = p2 - p1
    d2 = p4 - p3
    cross = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(cross) < 1e-14:
        return False
    dp = p3 - p1
    t = (dp[0] * d2[1] - dp[1] * d2[0]) / cross
    u = (dp[0] * d1[1] - dp[1] * d1[0]) / cross
    return (1e-9 < t < 1.0 - 1e-9) and (1e-9 < u < 1.0 - 1e-9)


def triangulate_polygon_with_holes(
    outer_ccw: np.ndarray,
    holes_ccw: list[np.ndarray],
) -> tuple[np.ndarray, np.ndarray]:
    """Triangulate a CCW outer polygon with one or more disjoint holes via Eberly hole bridging.

    Returns ``(vertices_2d, triangles)`` referencing the combined vertex array (outer vertices
    first ``[0..len(outer)-1]``, followed by each hole's vertices in order).
    """
    outer = ensure_ccw(np.asarray(outer_ccw, dtype=float))
    if not holes_ccw:
        return outer, ear_clip_triangulate(outer)

    # Master vertex pool: outer followed by each hole (stored in CW order for subtraction)
    all_pts_list: list[np.ndarray] = [outer]
    hole_blocks: list[tuple[float, int, np.ndarray]] = []
    offset = len(outer)
    for h in holes_ccw:
        h_cw = ensure_ccw(np.asarray(h, dtype=float))[::-1].copy()
        max_z = float(np.max(h_cw[:, 0]))
        hole_blocks.append((max_z, offset, h_cw))
        all_pts_list.append(h_cw)
        offset += len(h_cw)

    all_pts = np.vstack(all_pts_list)

    # Sort holes descending by rightmost (max z) coordinate (Eberly's algorithm)
    hole_blocks.sort(key=lambda item: item[0], reverse=True)

    # Current merged polygon ring as list of global indices into all_pts
    ring: list[int] = list(range(len(outer)))

    for _max_z, h_offset, h_cw in hole_blocks:
        m_h = len(h_cw)
        local_right = int(np.argmax(h_cw[:, 0]))
        h_idx = h_offset + local_right
        h_pt = all_pts[h_idx]

        # Find a mutually visible vertex on current ring (preferring closest vertex with z >= h_pt.z)
        best_ring_pos = None
        best_dist2 = float("inf")
        n_ring = len(ring)

        for pass_z_filter in (True, False):
            for r_pos, r_idx in enumerate(ring):
                r_pt = all_pts[r_idx]
                if pass_z_filter and r_pt[0] < h_pt[0] - 1e-9:
                    continue
                d2 = float(np.sum((r_pt - h_pt) ** 2))
                if d2 >= best_dist2 or d2 < 1e-18:
                    continue

                # Check visibility against all ring edges and all hole edges
                blocked = False
                for e in range(n_ring):
                    u, v = ring[e], ring[(e + 1) % n_ring]
                    if u == r_idx or v == r_idx:
                        continue
                    if _segments_properly_intersect(h_pt, r_pt, all_pts[u], all_pts[v]):
                        blocked = True
                        break
                if not blocked:
                    for e in range(m_h):
                        u, v = h_offset + e, h_offset + ((e + 1) % m_h)
                        if u == h_idx or v == h_idx:
                            continue
                        if _segments_properly_intersect(h_pt, r_pt, all_pts[u], all_pts[v]):
                            blocked = True
                            break
                if not blocked:
                    best_dist2 = d2
                    best_ring_pos = r_pos
            if best_ring_pos is not None:
                break

        if best_ring_pos is None:
            raise RuntimeError("Could not find visible bridge vertex for hole triangulation")

        # Splice hole (starting at local_right) into ring via double bridge edge
        hole_cycle = [h_offset + ((local_right + k) % m_h) for k in range(m_h)]
        bridge_r = ring[best_ring_pos]
        ring = (
            ring[: best_ring_pos + 1]
            + hole_cycle
            + [h_idx, bridge_r]
            + ring[best_ring_pos + 1 :]
        )

    # Ear-clip the bridged simple polygon in index space
    ring_pts = all_pts[ring]
    local_tris = ear_clip_triangulate(ring_pts)
    global_tris = np.asarray(
        [[ring[i0], ring[i1], ring[i2]] for i0, i1, i2 in local_tris], dtype=np.int64
    )
    # Filter any zero-area triangles created across duplicate bridge vertices
    v0 = all_pts[global_tris[:, 0]]
    v1 = all_pts[global_tris[:, 1]]
    v2 = all_pts[global_tris[:, 2]]
    areas2 = np.abs((v1[:, 0] - v0[:, 0]) * (v2[:, 1] - v0[:, 1]) - (v1[:, 1] - v0[:, 1]) * (v2[:, 0] - v0[:, 0]))
    global_tris = global_tris[areas2 > 1e-14]
    return all_pts, global_tris


def _extrude_loft_stations(
    name: str,
    station_xs: list[float],
    station_contours_zy: list[np.ndarray],
    *,
    cap_start: bool = True,
    cap_end: bool = True,
) -> TriMesh:
    """Loft/extrude a sequence of matched CCW ``(z, y)`` contours along ``+x``.

    Guarantees strictly outward normals:
      - Start cap (``x_min``): normal ``-x`` (direct CCW ``(z, y)`` triangle order)
      - End cap (``x_max``): normal ``+x`` (reversed ``(z, y)`` triangle order)
      - Side walls: outward normal across each segment ``i -> j``
    """
    if len(station_xs) < 2 or len(station_xs) != len(station_contours_zy):
        raise ValueError("Need >= 2 matched stations to loft")

    contours = [ensure_ccw(np.asarray(c, dtype=float)) for c in station_contours_zy]
    n_pts = len(contours[0])
    if any(len(c) != n_pts for c in contours):
        raise ValueError("All loft stations must have identical contour vertex counts")

    n_st = len(station_xs)
    verts_list: list[np.ndarray] = []
    for x_val, c_zy in zip(station_xs, contours):
        x_col = np.full(n_pts, float(x_val), dtype=float)
        # 3D coordinates are (x, y, z); contour is (z, y)
        verts_list.append(np.column_stack([x_col, c_zy[:, 1], c_zy[:, 0]]))
    vertices = np.vstack(verts_list)

    tri_chunks: list[np.ndarray] = []

    # Side walls between consecutive stations
    i_idx = np.arange(n_pts, dtype=np.int64)
    j_idx = (i_idx + 1) % n_pts
    for s in range(n_st - 1):
        off0 = s * n_pts
        off1 = (s + 1) * n_pts
        v00 = off0 + i_idx
        v01 = off0 + j_idx
        v10 = off1 + i_idx
        v11 = off1 + j_idx
        # Verified outward orientation: (v00, v10, v11) and (v00, v11, v01)
        t1 = np.column_stack([v00, v10, v11])
        t2 = np.column_stack([v00, v11, v01])
        tri_chunks.append(t1)
        tri_chunks.append(t2)

    # Start cap at x = station_xs[0] (normal -x)
    if cap_start:
        cap0 = triangulate_cap(contours[0])
        tri_chunks.append(cap0)

    # End cap at x = station_xs[-1] (normal +x => reversed winding)
    if cap_end:
        cap1 = triangulate_cap(contours[-1])[:, [0, 2, 1]] + (n_st - 1) * n_pts
        tri_chunks.append(cap1)

    triangles = np.vstack(tri_chunks)
    return TriMesh(name=name, vertices=vertices, triangles=triangles)


def check_mesh_watertight(mesh: TriMesh) -> MeshQualityReport:
    """Verify 0 open edges, 0 non-manifold edges, 0 degenerate triangles, positive volume,
    and report the minimum triangle quality (``cfd_ready`` adds the quality floor)."""
    verts = mesh.vertices
    tris = mesh.triangles

    # Quantize vertices to catch any accidentally duplicated coordinates cleanly
    rounded = np.round(verts, decimals=9)
    _, inv = np.unique(rounded, axis=0, return_inverse=True)
    remapped = inv[tris]

    # Count directed half-edges
    edge_counts: Counter[tuple[int, int]] = Counter()
    for a, b, c in remapped:
        edge_counts[(int(a), int(b))] += 1
        edge_counts[(int(b), int(c))] += 1
        edge_counts[(int(c), int(a))] += 1

    open_edges = 0
    non_manifold_edges = 0
    for (u, v), cnt in edge_counts.items():
        if cnt != 1:
            non_manifold_edges += 1
        if edge_counts.get((v, u), 0) != 1:
            open_edges += 1

    # Triangle areas & signed volume
    v0 = verts[tris[:, 0]]
    v1 = verts[tris[:, 1]]
    v2 = verts[tris[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    degenerate = int(np.sum(areas <= 1e-12))
    signed_vol = float(np.sum(np.einsum("ij,ij->i", v0, np.cross(v1, v2))) / 6.0)

    bmin = tuple(float(v) for v in np.min(verts, axis=0))
    bmax = tuple(float(v) for v in np.max(verts, axis=0))

    watertight = (
        open_edges == 0
        and non_manifold_edges == 0
        and degenerate == 0
        and signed_vol > 0.0
    )
    min_q = float(np.min(triangle_quality(np.stack([v0, v1, v2], axis=1)))) if len(tris) else 0.0

    return MeshQualityReport(
        name=mesh.name,
        n_vertices=len(verts),
        n_triangles=len(tris),
        open_edges=open_edges,
        non_manifold_edges=non_manifold_edges,
        degenerate_triangles=degenerate,
        signed_volume=signed_vol,
        bbox_min=bmin,  # type: ignore[arg-type]
        bbox_max=bmax,  # type: ignore[arg-type]
        watertight=watertight,
        min_triangle_quality=min_q,
        cfd_ready=watertight and min_q >= MIN_TRIANGLE_QUALITY,
    )


def _require_cfd_ready(mesh: TriMesh) -> MeshQualityReport:
    """Raise if a per-part CFD STL is not watertight or has near-collinear triangles."""
    rep = check_mesh_watertight(mesh)
    if not rep.watertight:
        raise RuntimeError(f"Generated STL for {mesh.name!r} failed watertightness check: {rep}")
    if not rep.cfd_ready:
        raise RuntimeError(
            f"Generated STL for {mesh.name!r} has near-collinear triangles "
            f"(min quality {rep.min_triangle_quality:.2e} < {MIN_TRIANGLE_QUALITY:.0e}); "
            "OpenFOAM surfaceCheck would flag it as self-intersecting"
        )
    return rep


def _format_ascii_stl_region(mesh: TriMesh) -> str:
    """Format a single ``solid <name> ... endsolid <name>`` ASCII STL block."""
    v0 = mesh.vertices[mesh.triangles[:, 0]]
    v1 = mesh.vertices[mesh.triangles[:, 1]]
    v2 = mesh.vertices[mesh.triangles[:, 2]]
    normals = np.cross(v1 - v0, v2 - v0)
    norms = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.divide(normals, np.maximum(norms, 1e-30))

    lines: list[str] = [f"solid {mesh.name}"]
    append = lines.append
    for n, a, b, c in zip(normals, v0, v1, v2):
        append(f"  facet normal {n[0]:.8e} {n[1]:.8e} {n[2]:.8e}")
        append("    outer loop")
        append(f"      vertex {a[0]:.8e} {a[1]:.8e} {a[2]:.8e}")
        append(f"      vertex {b[0]:.8e} {b[1]:.8e} {b[2]:.8e}")
        append(f"      vertex {c[0]:.8e} {c[1]:.8e} {c[2]:.8e}")
        append("    endloop")
        append("  endfacet")
    append(f"endsolid {mesh.name}")
    return "\n".join(lines) + "\n"


def build_wing_meshes(
    geom: WingGeometry,
    *,
    verify: bool = True,
) -> dict[str, TriMesh]:
    """Build closed, watertight per-part ``TriMesh`` objects for RapidFOAM.

    Each wing element and the endplate is a standalone closed manifold STL so RapidFOAM
    automatically runs ``surfaceCheck`` per file and emits ``forces_<part>`` per element.
    When ``endplate.enabled`` is True and ``endplate.junction_mode == 'embed'``, wing tips
    extend by ``embed_m`` into the endplate thickness (paired with RapidFOAM's
    ``snap.multiRegionFeatureSnap: true``).
    """
    meshes: dict[str, TriMesh] = {}
    ep = geom.design.endplate
    n_elems = len(geom.stations[0].elements)

    base_xs = [st.x for st in geom.stations]
    wing_xs = list(base_xs)
    if ep.enabled and ep.junction_mode == "embed" and ep.embed_m > 0.0:
        wing_xs[-1] = min(geom.endplate_x_inner + ep.embed_m, geom.endplate_x_outer - 1e-4)

    for idx in range(n_elems):
        elem_name = geom.stations[0].elements[idx].name
        contours = [st.elements[idx].contour_zy for st in geom.stations]
        mesh = _extrude_loft_stations(elem_name, wing_xs, contours, cap_start=True, cap_end=True)
        if verify:
            _require_cfd_ready(mesh)
        meshes[elem_name] = mesh

    if ep.enabled and geom.endplate_outline_zy is not None:
        ep_mesh = _extrude_loft_stations(
            "endplate",
            [geom.endplate_x_inner, geom.endplate_x_outer],
            [geom.endplate_outline_zy, geom.endplate_outline_zy],
            cap_start=True,
            cap_end=True,
        )
        if verify:
            _require_cfd_ready(ep_mesh)
        meshes["endplate"] = ep_mesh

    if geom.footplate_box is not None:
        fb = geom.footplate_box
        fp_poly = ensure_ccw(
            np.array(
                [
                    [fb.min[2], fb.min[1]],
                    [fb.max[2], fb.min[1]],
                    [fb.max[2], fb.max[1]],
                    [fb.min[2], fb.max[1]],
                ],
                dtype=float,
            )
        )
        fp_mesh = _extrude_loft_stations(
            "footplate",
            [fb.min[0], fb.max[0]],
            [fp_poly, fp_poly],
            cap_start=True,
            cap_end=True,
        )
        if verify:
            _require_cfd_ready(fp_mesh)
        meshes["footplate"] = fp_mesh

    return meshes


def export_wing_stls(
    geom: WingGeometry,
    output_dir: str | Path,
    *,
    verify: bool = True,
) -> tuple[dict[str, Path], dict[str, MeshQualityReport]]:
    """Export per-part closed watertight ASCII STLs to ``output_dir``.

    Returns ``(stl_paths, reports)`` where ``stl_paths`` maps clean patch stems
    (e.g. ``'mainplane'``, ``'flap1'``, ``'flap2'``, ``'endplate'``) to STL paths.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    meshes = build_wing_meshes(geom, verify=verify)

    stl_paths: dict[str, Path] = {}
    reports: dict[str, MeshQualityReport] = {}
    for name, mesh in meshes.items():
        reports[name] = _require_cfd_ready(mesh) if verify else check_mesh_watertight(mesh)
        path = out / f"{name}.stl"
        path.write_text(_format_ascii_stl_region(mesh), encoding="utf-8")
        stl_paths[name] = path

    return stl_paths, reports


def export_combined_stl(
    geom: WingGeometry,
    output_path: str | Path,
    *,
    verify: bool = True,
) -> tuple[Path, MeshQualityReport]:
    """Export a single zero-overlap, planar-trimmed watertight multi-region ASCII STL.

    Wings terminate cleanly at ``x = endplate_x_inner`` (no internal cap), and the inner
    endplate face is triangulated around exact matching airfoil cutouts so every junction
    half-edge matches cleanly with zero internal penetration.
    """
    ep = geom.design.endplate
    n_elems = len(geom.stations[0].elements)
    xs = [st.x for st in geom.stations]
    xs[-1] = geom.endplate_x_inner

    region_meshes: list[TriMesh] = []
    hole_contours: list[np.ndarray] = []

    for idx in range(n_elems):
        elem_name = geom.stations[0].elements[idx].name
        contours = [st.elements[idx].contour_zy for st in geom.stations]
        # Open at endplate_x_inner if endplate is enabled (closed by endplate hole ring)
        mesh = _extrude_loft_stations(
            elem_name,
            xs,
            contours,
            cap_start=True,
            cap_end=not ep.enabled,
        )
        region_meshes.append(mesh)
        if ep.enabled:
            hole_contours.append(ensure_ccw(contours[-1]))

    if ep.enabled and geom.endplate_outline_zy is not None:
        ep_outer = ensure_ccw(geom.endplate_outline_zy)
        # Inner face at x = endplate_x_inner with exact airfoil cutouts (normal -x)
        inner_2d, inner_tris = triangulate_polygon_with_holes(ep_outer, hole_contours)
        x_in = np.full(len(inner_2d), geom.endplate_x_inner, dtype=float)
        inner_verts = np.column_stack([x_in, inner_2d[:, 1], inner_2d[:, 0]])

        # Outer face at x = endplate_x_outer (solid, normal +x)
        n_ep = len(ep_outer)
        x_out = np.full(n_ep, geom.endplate_x_outer, dtype=float)
        outer_verts = np.column_stack([x_out, ep_outer[:, 1], ep_outer[:, 0]])
        outer_offset = len(inner_verts)
        outer_tris = ear_clip_triangulate(ep_outer)[:, [0, 2, 1]] + outer_offset

        # Perimeter side walls connecting outer ring [0..n_ep-1] on inner face to outer face
        i_idx = np.arange(n_ep, dtype=np.int64)
        j_idx = (i_idx + 1) % n_ep
        v00 = i_idx
        v01 = j_idx
        v10 = outer_offset + i_idx
        v11 = outer_offset + j_idx
        side_t1 = np.column_stack([v00, v10, v11])
        side_t2 = np.column_stack([v00, v11, v01])

        ep_mesh = TriMesh(
            name="endplate",
            vertices=np.vstack([inner_verts, outer_verts]),
            triangles=np.vstack([inner_tris, outer_tris, side_t1, side_t2]),
        )
        region_meshes.append(ep_mesh)

    # Combine all regions to verify global watertightness
    all_verts_list: list[np.ndarray] = []
    all_tris_list: list[np.ndarray] = []
    v_off = 0
    for rm in region_meshes:
        all_verts_list.append(rm.vertices)
        all_tris_list.append(rm.triangles + v_off)
        v_off += len(rm.vertices)

    combined = TriMesh(
        name=geom.design.name,
        vertices=np.vstack(all_verts_list),
        triangles=np.vstack(all_tris_list),
    )
    report = check_mesh_watertight(combined)
    if verify and not report.watertight:
        raise RuntimeError(f"Combined planar-trimmed STL failed watertight check: {report}")

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(_format_ascii_stl_region(rm) for rm in region_meshes)
    out_path.write_text(content, encoding="utf-8")
    return out_path, report
