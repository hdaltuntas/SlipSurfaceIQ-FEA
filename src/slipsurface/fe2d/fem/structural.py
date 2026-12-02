"""Structural element groups: Timoshenko beam, bar (bolt/anchor) and zero-thickness
interface. All groups work on arrays of (active) elements; the solver treats them through
the same small protocol as the continuum blocks:

* ``edofs(dm, ids)``                    global DOFs of elements ``ids`` (n, nd)
* ``zero_state()``                      committed state arrays (full block size)
* ``activate(state, ids)``              reset / initialise newly activated elements
* ``integrate(state, ids, du_e, p)``    trial state (subset), f_int (n, nd), K_t (n, nd, nd)
* ``elastic_K(ids)``                    elastic stiffness (n, nd, nd)
* ``body_force(ids)``                   self-weight nodal forces (n, nd)
* ``pore_force(ids, p)``                (interfaces) joint water pressure as external force

Beam (BEAM2, DOFs ux, uy, theta per node; plane strain, per metre): two-node Timoshenko
element with the exact (interdependent interpolation) stiffness — exact for nodal loads
with any number of elements, no shear locking; E' = E / (1 - nu^2). Elastic (liner
plasticity is a v2 item). Self-weight is lumped to the end nodes.
Element end forces are reported as N (tension +), V, M in the local frame.

Bar (BAR2): axial spring EA/s with yield |N| <= T_yield/s (elastic-perfectly plastic) and
pretension T0/s introduced as an initial axial force when the bar is activated.

Interface (IFACE4/IFACE6): Goodman joint with diagonal stiffness (ks, kn), nodal
(Newton-Cotes: trapezoidal / Simpson) integration, Mohr-Coulomb slip
``|tau| + sigma_n tan(phi) - c <= 0`` with dilatancy psi and tension cut-off
``sigma_n <= sigma_t`` (gap). Tractions are effective; the joint water pressure enters
as an external force (``pore_force``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from ..core.enums import Analysis, ElemType, PlasticFlag
from ..model.materials import BoltSpec, BondSlipSpec, InterfaceSpec, LinerSpec
from ..model.mesh import ElementBlock
from .bond_slip import bond_slip_return

Arr = NDArray[np.float64]
_SMALL = 1e-8


# ============================================================================== beam
class BeamGroup:
    kind = "beam"
    nd = 6

    def __init__(self, block: ElementBlock, coords: Arr, spec: LinerSpec, analysis: Analysis):
        if analysis is Analysis.AXISYMMETRIC:
            raise NotImplementedError("beam elements in axisymmetry are not available yet")
        self.block, self.tag, self.spec = block, block.tag, spec
        X = coords[block.conn]  # (ne, 2, 2)
        d = X[:, 1] - X[:, 0]
        L = np.linalg.norm(d, axis=1)
        if np.any(L <= 0):
            raise ValueError(f"beam '{self.tag}': zero-length element")
        self.L, self.c, self.s = L, d[:, 0] / L, d[:, 1] / L
        ne = L.size
        T = np.zeros((ne, 6, 6))
        for o in (0, 3):
            T[:, o, o] = self.c
            T[:, o, o + 1] = self.s
            T[:, o + 1, o] = -self.s
            T[:, o + 1, o + 1] = self.c
            T[:, o + 2, o + 2] = 1.0
        self.T = T
        self.update_spec(spec)

    def update_spec(self, spec: LinerSpec) -> None:
        """Rebuild local and global elastic stiffness matrices for updated section properties."""
        self.spec = spec
        L = self.L
        ne = L.size
        Ep = spec.E / (1.0 - spec.nu**2)
        G = spec.E / (2.0 * (1.0 + spec.nu))
        EA, EI, GA = Ep * spec.A, Ep * spec.I, G * spec.As
        Kl = np.zeros((ne, 6, 6))
        ka = EA / L
        for i, j, v in ((0, 0, 1), (0, 3, -1), (3, 0, -1), (3, 3, 1)):
            Kl[:, i, j] += v * ka
        # bending + shear: exact two-node Timoshenko stiffness (interdependent
        # interpolation; Przemieniecki 1968) on [w1, th1, w2, th2] = local dofs 1, 2, 4, 5,
        # theta = dw/dx - gamma counter-clockwise; As = 0 gives Euler-Bernoulli
        phi = 12.0 * EI / (GA * L**2) if GA > 0 else np.zeros(ne)
        c0 = EI / ((1.0 + phi) * L**3)
        kbs = np.empty((ne, 4, 4))
        L2 = L * L
        rows = (
            (12.0, 6.0 * L, -12.0, 6.0 * L),
            (6.0 * L, (4.0 + phi) * L2, -6.0 * L, (2.0 - phi) * L2),
            (-12.0, -6.0 * L, 12.0, -6.0 * L),
            (6.0 * L, (2.0 - phi) * L2, -6.0 * L, (4.0 + phi) * L2),
        )
        for a in range(4):
            for b in range(4):
                kbs[:, a, b] = c0 * rows[a][b]
        idx = [1, 2, 4, 5]
        for a in range(4):
            for b in range(4):
                Kl[:, idx[a], idx[b]] += kbs[:, a, b]
        self.Kl = Kl
        self.Kg = np.einsum("eji,ejk,ekl->eil", self.T, Kl, self.T)  # T^T K T

    @property
    def ne(self) -> int:
        return self.block.ne

    def nodes(self, ids: NDArray[np.int64]) -> NDArray[np.int64]:
        return self.block.conn[ids]

    def edofs(self, node_dofs: NDArray[np.int64], ids: NDArray[np.int64]) -> NDArray[np.int64]:
        return node_dofs[self.block.conn[ids]].reshape(ids.size, 6)

    def zero_state(self) -> dict[str, Arr]:
        return {"f": np.zeros((self.ne, 6))}  # global end forces on the element

    def activate(self, state: dict[str, Arr], ids: NDArray[np.int64]) -> None:
        state["f"][ids] = 0.0

    def integrate(self, state: dict[str, Arr], ids: NDArray[np.int64], du_e: Arr, p: Arr | None):
        K = self.Kg[ids]
        f = state["f"][ids] + np.einsum("eij,ej->ei", K, du_e)
        return {"f": f}, f, K, np.zeros((ids.size, 1), dtype=np.uint8)

    def elastic_K(self, ids: NDArray[np.int64]) -> Arr:
        return self.Kg[ids]

    def body_force(self, ids: NDArray[np.int64]) -> Arr:
        w = self.spec.unit_weight * self.spec.A * self.L[ids]
        fe = np.zeros((ids.size, 6))
        fe[:, 1] = fe[:, 4] = -0.5 * w
        return fe

    def end_forces(self, f: Arr) -> Arr:
        """(ne, 2, 3) local [N, V, M] at both ends (N tension +, beam sign convention)."""
        fl = np.einsum("eij,ej->ei", self.T, f)
        out = np.empty((f.shape[0], 2, 3))
        out[:, 0] = -fl[:, 0:3]
        out[:, 1] = fl[:, 3:6]
        return out


# =============================================================================== bar
class BarGroup:
    kind = "bar"
    nd = 4

    def __init__(self, block: ElementBlock, coords: Arr, spec: BoltSpec, analysis: Analysis):
        if analysis is Analysis.AXISYMMETRIC:
            raise NotImplementedError("bar elements in axisymmetry are not available yet")
        self.block, self.tag, self.spec = block, block.tag, spec
        X = coords[block.conn]
        d = X[:, 1] - X[:, 0]
        L = np.linalg.norm(d, axis=1)
        if np.any(L <= 0):
            raise ValueError(f"bar '{self.tag}': zero-length element")
        self.L = L
        self.e = d / L[:, None]
        s = spec.spacing_out_of_plane  # 2D equivalence EA/s, T/s
        self.k = spec.EA / s / L
        self.Ny = spec.T_yield / s
        self.N0 = spec.pretension / s
        b = np.concatenate([-self.e, self.e], axis=1)  # (ne, 4)
        self.b = b

    @property
    def ne(self) -> int:
        return self.block.ne

    def edofs(self, node_dofs: NDArray[np.int64], ids: NDArray[np.int64]) -> NDArray[np.int64]:
        return node_dofs[self.block.conn[ids]][:, :, :2].reshape(ids.size, 4)

    def zero_state(self) -> dict[str, Arr]:
        return {"N": np.zeros(self.ne)}

    def activate(self, state: dict[str, Arr], ids: NDArray[np.int64]) -> None:
        state["N"][ids] = self.N0

    def integrate(self, state: dict[str, Arr], ids: NDArray[np.int64], du_e: Arr, p: Arr | None):
        b, k = self.b[ids], self.k[ids]
        N = state["N"][ids] + k * np.einsum("ei,ei->e", b, du_e)
        y = np.abs(N) > self.Ny
        N = np.where(y, np.sign(N) * self.Ny, N)
        kt = np.where(y, _SMALL * k, k)
        f = N[:, None] * b
        K = kt[:, None, None] * np.einsum("ei,ej->eij", b, b)
        return {"N": N}, f, K, y.astype(np.uint8)[:, None]

    def elastic_K(self, ids: NDArray[np.int64]) -> Arr:
        b = self.b[ids]
        return self.k[ids][:, None, None] * np.einsum("ei,ej->eij", b, b)

    def body_force(self, ids: NDArray[np.int64]) -> Arr:
        return np.zeros((ids.size, 4))


# ======================================================================= bonded bar
class BondedBarGroup:
    """Embedded axial tendon segment with finite distributed bond-slip transfer.

    BOND4 connectivity is ``[host_a, host_b, slip_a, slip_b]``. Host nodes carry
    ordinary 2-D displacement. Slip nodes carry one scalar coordinate s such that
    tendon axial displacement at a station is ``e.u_host + s``. This coordinate
    transformation enforces transverse embedment exactly without an artificial normal
    penalty spring.
    """

    kind = "bond"
    nd = 6

    _XI = np.array([-1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0)])
    _SHAPE = np.column_stack([(1.0 - _XI) * 0.5, (1.0 + _XI) * 0.5])

    def __init__(
        self,
        block: ElementBlock,
        coords: Arr,
        bar: BoltSpec,
        bond: BondSlipSpec,
        analysis: Analysis,
    ) -> None:
        if block.etype is not ElemType.BOND4:
            raise ValueError("BondedBarGroup requires BOND4 connectivity")
        if analysis is not Analysis.PLANE_STRAIN:
            raise NotImplementedError("embedded bonded bars currently support plane strain only")
        self.block, self.tag, self.spec, self.bond_spec = block, block.tag, bar, bond
        host = block.conn[:, :2]
        slip = block.conn[:, 2:]
        if not np.allclose(coords[host], coords[slip], rtol=0.0, atol=1e-12):
            raise ValueError(f"bond '{self.tag}': scalar slip nodes must coincide with host nodes")
        d = coords[host[:, 1]] - coords[host[:, 0]]
        length = np.linalg.norm(d, axis=1)
        if np.any(length <= 0):
            raise ValueError(f"bond '{self.tag}': zero-length element")
        self.L = length
        self.e = d / length[:, None]
        self.scalar_nodes = np.unique(slip)
        spacing = bar.spacing_out_of_plane
        self.k = bar.EA / spacing / length
        self.Ny = bar.T_yield / spacing
        self.N0 = bar.pretension / spacing
        self.kb = bond.stiffness / spacing
        self.qmax = bond.strength / spacing
        self._scaled_bond = BondSlipSpec(bond.name, self.kb, self.qmax)
        self.b = np.column_stack([
            -self.e[:, 0], -self.e[:, 1], self.e[:, 0], self.e[:, 1],
            -np.ones(self.ne), np.ones(self.ne),
        ])

    @property
    def ne(self) -> int:
        return self.block.ne

    def edofs(self, node_dofs: NDArray[np.int64], ids: NDArray[np.int64]) -> NDArray[np.int64]:
        host = node_dofs[self.block.conn[ids, :2], :2].reshape(ids.size, 4)
        slip = node_dofs[self.block.conn[ids, 2:], 0]
        out = np.column_stack([host, slip])
        if np.any(out < 0):
            raise ValueError(f"bond '{self.tag}': active element has missing DOFs")
        return out

    def zero_state(self) -> dict[str, Arr]:
        return {"N": np.zeros(self.ne), "q": np.zeros((self.ne, 2))}

    def activate(self, state: dict[str, Arr], ids: NDArray[np.int64]) -> None:
        state["N"][ids] = self.N0
        state["q"][ids] = 0.0

    def _bond_terms(self, ids: NDArray[np.int64], q: Arr, kt: Arr) -> tuple[Arr, Arr]:
        weight = 0.5 * self.L[ids]
        f = np.einsum("gi,eg,e->ei", self._SHAPE, q, weight)
        K = np.einsum("gi,eg,gj,e->eij", self._SHAPE, kt, self._SHAPE, weight)
        return f, K

    def integrate(self, state: dict[str, Arr], ids: NDArray[np.int64], du_e: Arr, p: Arr | None):
        b, k = self.b[ids], self.k[ids]
        axial_inc = np.einsum("ei,ei->e", b, du_e)
        N_trial = state["N"][ids] + k * axial_inc
        bar_yield = np.abs(N_trial) > self.Ny
        N = np.where(bar_yield, np.sign(N_trial) * self.Ny, N_trial)
        kt_bar = np.where(bar_yield, _SMALL * k, k)

        slip_inc = du_e[:, 4:6] @ self._SHAPE.T
        q, kt_bond, bond_yield = bond_slip_return(
            state["q"][ids], slip_inc, self._scaled_bond
        )
        f = N[:, None] * b
        K = kt_bar[:, None, None] * np.einsum("ei,ej->eij", b, b)
        f_bond, K_bond = self._bond_terms(ids, q, kt_bond)
        f[:, 4:6] += f_bond
        K[:, 4:6, 4:6] += K_bond
        flags = np.column_stack([bar_yield, bond_yield]).astype(np.uint8)
        return {"N": N, "q": q}, f, K, flags

    def elastic_K(self, ids: NDArray[np.int64]) -> Arr:
        b = self.b[ids]
        K = self.k[ids, None, None] * np.einsum("ei,ej->eij", b, b)
        kt = np.full((ids.size, 2), self.kb)
        _, K_bond = self._bond_terms(ids, np.zeros((ids.size, 2)), kt)
        K[:, 4:6, 4:6] += K_bond
        return K

    def body_force(self, ids: NDArray[np.int64]) -> Arr:
        return np.zeros((ids.size, self.nd))

    def slip_points(self, reported_u: Arr) -> Arr:
        """Relative tendon/host axial slip at the two Gauss points."""
        nodal = reported_u[self.block.conn[:, 2:], 0]
        return nodal @ self._SHAPE.T


# ===================================================================== unbonded tendon
class UnbondedTendonGroup:
    """Unbonded free tendon / wall-head connector in series with a BOND4 bonded tail.

    TENDON3 connectivity is ``[head, bond_host, bond_slip]``. ``head`` and
    ``bond_host`` carry ordinary 2-D displacements; ``bond_slip`` carries the scalar
    axial-slip DOF shared with the start of the BOND4 chain. Axial extension along the
    tendon axis ``e`` is ``e . (u_bond_host - u_head) + s_bond_slip``.
    """

    kind = "tendon"
    nd = 5

    def __init__(
        self, block: ElementBlock, coords: Arr, spec: BoltSpec, analysis: Analysis
    ) -> None:
        if block.etype is not ElemType.TENDON3:
            raise ValueError("UnbondedTendonGroup requires TENDON3 connectivity")
        if analysis is not Analysis.PLANE_STRAIN:
            raise NotImplementedError("unbonded tendon connectors currently support plane strain")
        self.block, self.tag, self.spec = block, block.tag, spec
        head = block.conn[:, 0]
        bond_host = block.conn[:, 1]
        bond_slip = block.conn[:, 2]
        if not np.allclose(coords[bond_host], coords[bond_slip], rtol=0.0, atol=1e-12):
            raise ValueError(
                f"tendon '{self.tag}': scalar slip node must coincide with bond-start host node"
            )
        d = coords[bond_host] - coords[head]
        length = np.linalg.norm(d, axis=1)
        if np.any(length <= 0):
            raise ValueError(f"tendon '{self.tag}': zero-length element")
        self.L = length
        self.e = d / length[:, None]
        self.scalar_nodes = np.unique(bond_slip)
        spacing = spec.spacing_out_of_plane
        self.k = spec.EA / spacing / length
        self.Ny = spec.T_yield / spacing
        self.N0 = spec.pretension / spacing
        self.b = np.column_stack([
            -self.e[:, 0], -self.e[:, 1], self.e[:, 0], self.e[:, 1], np.ones(self.ne),
        ])

    @property
    def ne(self) -> int:
        return self.block.ne

    def edofs(self, node_dofs: NDArray[np.int64], ids: NDArray[np.int64]) -> NDArray[np.int64]:
        ends = node_dofs[self.block.conn[ids, :2], :2].reshape(ids.size, 4)
        slip = node_dofs[self.block.conn[ids, 2], 0]
        out = np.column_stack([ends, slip])
        if np.any(out < 0):
            raise ValueError(f"tendon '{self.tag}': active element has missing DOFs")
        return out

    def zero_state(self) -> dict[str, Arr]:
        return {"N": np.zeros(self.ne)}

    def activate(self, state: dict[str, Arr], ids: NDArray[np.int64]) -> None:
        state["N"][ids] = self.N0

    def integrate(self, state: dict[str, Arr], ids: NDArray[np.int64], du_e: Arr, p: Arr | None):
        b, k = self.b[ids], self.k[ids]
        N = state["N"][ids] + k * np.einsum("ei,ei->e", b, du_e)
        y = np.abs(N) > self.Ny
        N = np.where(y, np.sign(N) * self.Ny, N)
        kt = np.where(y, _SMALL * k, k)
        f = N[:, None] * b
        K = kt[:, None, None] * np.einsum("ei,ej->eij", b, b)
        return {"N": N}, f, K, y.astype(np.uint8)[:, None]

    def elastic_K(self, ids: NDArray[np.int64]) -> Arr:
        b = self.b[ids]
        return self.k[ids, None, None] * np.einsum("ei,ej->eij", b, b)

    def body_force(self, ids: NDArray[np.int64]) -> Arr:
        return np.zeros((ids.size, self.nd))


# ========================================================================= interface
@dataclass(frozen=True)
class _IfaceRule:
    xi: Arr  # IP positions along the face (= nodes)
    w: Arr  # Newton-Cotes weights on [-1, 1]


_RULES = {
    2: _IfaceRule(np.array([-1.0, 1.0]), np.array([1.0, 1.0])),
    3: _IfaceRule(np.array([-1.0, 1.0, 0.0]), np.array([1 / 3, 1 / 3, 4 / 3])),  # [a, b, mid]
}


def interface_return(
    t_tr: Arr, ks: float, kn: float, c: float, tphi: float, tpsi: float, st: float
) -> tuple[Arr, Arr, NDArray[np.uint8]]:
    """Return mapping for traction trials (m, 2) = [tau, sigma_n]; returns t, D (m,2,2), flag."""
    # Three yield planes: +/-tau + sigma_n*tan(phi) <= c, sigma_n <= st.
    # A trial in tension can return to the shear plane under dilatant flow;
    # therefore tension-first clipping is not a valid multi-surface return.
    cap = min(st, c / tphi) if tphi > 0 else st
    A = np.array([[1.0, tphi], [-1.0, tphi], [0.0, 1.0]])
    B = np.array([[1.0, tpsi], [-1.0, tpsi], [0.0, 1.0]])
    limits = np.array([c, c, cap])
    K = np.diag([ks, kn])
    trial = t_tr.copy()
    if ks == 0:
        trial[:, 0] = 0.0  # a frictionless joint cannot retain an initial shear traction
    scale = np.maximum(
        1.0, np.max(np.abs(trial), axis=1) + abs(c) + (abs(cap) if np.isfinite(cap) else 0)
    )
    tol = 1e-11 * scale
    t = trial.copy()
    D = np.broadcast_to(K, (len(trial), 2, 2)).copy()
    flag = np.zeros(len(trial), dtype=np.uint8)
    pending = np.any(trial @ A.T - limits > tol[:, None], axis=1)
    # Test active sets with nonnegative plastic multipliers and admissible stresses.
    # All small inverses depend only on properties, never on the integration point.
    for active in ((0,), (1,), (2,), (0, 1), (0, 2), (1, 2)):
        if 2 in active and not np.isfinite(cap):
            continue
        ids = np.flatnonzero(pending)
        if not ids.size:
            break
        aa, bb = A[list(active)], B[list(active)]
        H = aa @ K @ bb.T
        if np.linalg.matrix_rank(H) < len(active):
            continue
        inv = np.linalg.inv(H)
        lam = (trial[ids] @ aa.T - limits[list(active)]) @ inv.T
        candidate = trial[ids] - lam @ bb @ K
        ok = np.all(lam >= -tol[ids, None] / max(ks, kn), axis=1)
        ok &= np.all(candidate @ A.T - limits <= tol[ids, None], axis=1)
        accept = ids[ok]
        t[accept] = candidate[ok]
        D[accept] = K - K @ bb.T @ inv @ aa @ K
        flag[accept] = PlasticFlag.TENSION if 2 in active else PlasticFlag.SHEAR
        if tphi > 0 and abs(cap - c / tphi) <= 1e-12 * max(1.0, abs(cap)):
            apex = (np.abs(t[accept, 0]) <= tol[accept]) & (
                np.abs(t[accept, 1] - cap) <= tol[accept]
            )
            flag[accept[apex]] = PlasticFlag.APEX
        pending[accept] = False
    if np.any(pending):
        raise ValueError("interface return has no admissible active set")
    return t, D, flag


class InterfaceGroup:
    kind = "interface"

    def __init__(
        self, block: ElementBlock, coords: Arr, spec: InterfaceSpec, analysis: Analysis
    ) -> None:
        if spec.law != "goodman":
            raise ValueError(
                "InterfaceGroup is Goodman-only; select normal contact via StaticSolver"
            )
        self.block, self.tag, self.spec = block, block.tag, spec
        npe = 2 if block.etype is ElemType.IFACE4 else 3
        self.npe = npe
        self.nd = 4 * npe
        conn = block.conn
        self.f1, self.f2 = conn[:, :npe], conn[:, npe:]
        X1 = coords[self.f1]  # (ne, npe, 2) face-1 geometry
        rule = _RULES[npe]
        xi = rule.xi
        if npe == 2:
            dN = np.array([[-0.5, 0.5], [-0.5, 0.5]])  # (ip, node)
        else:  # nodes [a, b, mid]
            dN = np.stack([xi - 0.5, xi + 0.5, -2 * xi], axis=1)
        Tg = np.einsum("pn,enj->epj", dN, X1)  # dx/dxi at IPs (ne, ip, 2)
        J = np.linalg.norm(Tg, axis=2)
        if np.any(J <= 0):
            raise ValueError(f"interface '{self.tag}': degenerate face")
        s = Tg / J[..., None]
        n = np.stack([-s[..., 1], s[..., 0]], axis=-1)  # left normal
        self.R = np.stack([s, n], axis=-1)  # (ne, ip, 2, 2): columns s, n
        w = J * rule.w[None, :]
        self.xip = X1  # IP = node positions of face 1 (ip order = node order)
        if analysis is Analysis.AXISYMMETRIC:
            w = w * X1[..., 0]
        self.w = w
        self.ks, self.kn = spec.ks, spec.kn
        self.set_strength_factor(1.0)
        # element matrix of relative displacement at IP k: du_rel(k) = u2_k - u1_k
        nd = self.nd
        self.Brel = np.zeros((npe, 2, nd))
        for k in range(npe):
            for j in range(2):
                self.Brel[k, j, 2 * k + j] = -1.0
                self.Brel[k, j, 2 * (npe + k) + j] = 1.0

    def set_strength_factor(self, F: float) -> None:
        """Strength reduction (SRF): c/F, tan(phi)/F, psi -> min(psi, phi_F)."""
        sp = self.spec
        self.c = sp.c / F
        self.tphi = math.tan(math.radians(sp.phi)) / F
        self.tpsi = min(math.tan(math.radians(sp.psi)), self.tphi)
        self.symmetric = abs(self.tphi - self.tpsi) < 1e-14

    @property
    def ne(self) -> int:
        return self.block.ne

    def edofs(self, node_dofs: NDArray[np.int64], ids: NDArray[np.int64]) -> NDArray[np.int64]:
        return node_dofs[self.block.conn[ids]][:, :, :2].reshape(ids.size, self.nd)

    def zero_state(self) -> dict[str, Arr]:
        return {"t": np.zeros((self.ne, self.npe, 2))}

    def activate(self, state: dict[str, Arr], ids: NDArray[np.int64]) -> None:
        state["t"][ids] = 0.0

    def _local_jump(self, ids: NDArray[np.int64], du_e: Arr) -> Arr:
        dg = np.einsum("pjd,ed->epj", self.Brel, du_e)  # global jump (n, ip, 2)
        return np.einsum("epji,epj->epi", self.R[ids], dg)  # local [s, n]

    def _assemble(self, ids: NDArray[np.int64], t: Arr, D: Arr) -> tuple[Arr, Arr]:
        R, w = self.R[ids], self.w[ids]
        tg = np.einsum("epij,epj->epi", R, t) * w[..., None]  # global traction x weight
        f = np.einsum("pjd,epj->ed", self.Brel, tg)
        Dg = np.einsum("epij,epjk,eplk->epil", R, D, R) * w[..., None, None]
        K = np.einsum("pid,epil,plf->edf", self.Brel, Dg, self.Brel)
        return f, K

    def integrate(self, state: dict[str, Arr], ids: NDArray[np.int64], du_e: Arr, p: Arr | None):
        dloc = self._local_jump(ids, du_e)
        t_tr = state["t"][ids] + dloc * np.array([self.ks, self.kn])
        t, D, fl = interface_return(t_tr.reshape(-1, 2), self.ks, self.kn, self.c, self.tphi,
                                    self.tpsi, self.spec.sig_t)  # fmt: skip
        t = t.reshape(t_tr.shape)
        D = D.reshape(*t_tr.shape[:2], 2, 2)
        f, K = self._assemble(ids, t, D)
        return {"t": t}, f, K, fl.reshape(t_tr.shape[:2])

    def elastic_K(self, ids: NDArray[np.int64]) -> Arr:
        D = np.zeros((ids.size, self.npe, 2, 2))
        D[..., 0, 0], D[..., 1, 1] = self.ks, self.kn
        return self._assemble(ids, np.zeros((ids.size, self.npe, 2)), D)[1]

    def body_force(self, ids: NDArray[np.int64]) -> Arr:
        return np.zeros((ids.size, self.nd))

    def pore_force(self, ids: NDArray[np.int64], p: Arr) -> Arr:
        """Joint water pressure p (n, ip) pushing face 2 along +n and face 1 along -n."""
        n = self.R[ids][..., :, 1]  # (n, ip, 2)
        tg = p[..., None] * n * self.w[ids][..., None]
        return np.einsum("pjd,epj->ed", self.Brel, tg)

    def initial_traction(self, ids: NDArray[np.int64], sig_nodes: Arr) -> Arr:
        """Tractions (tau, sigma_n) from nodal continuum stresses at face-2 nodes."""
        return self.traction_from_stress(ids, sig_nodes[self.f2[ids]])

    def traction_from_stress(self, ids: NDArray[np.int64], s: Arr) -> Arr:
        """Local tractions (tau, sigma_n) of stresses ``s`` (n, ip, 4) at the IPs."""
        Sxy = np.zeros((*s.shape[:2], 2, 2))
        Sxy[..., 0, 0], Sxy[..., 1, 1] = s[..., 0], s[..., 1]
        Sxy[..., 0, 1] = Sxy[..., 1, 0] = s[..., 3]
        R = self.R[ids]
        n = R[..., :, 1]
        tr = np.einsum("epij,epj->epi", Sxy, n)  # traction on a face with normal n
        return np.einsum("epji,epj->epi", R, tr)


GROUP_TYPES = {ElemType.BEAM2: BeamGroup, ElemType.BAR2: BarGroup,
               ElemType.TENDON3: UnbondedTendonGroup,
               ElemType.IFACE4: InterfaceGroup, ElemType.IFACE6: InterfaceGroup}  # fmt: skip
