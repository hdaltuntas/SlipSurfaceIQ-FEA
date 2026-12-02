# B5 unbonded pretensioned tendon / wall-head connector (`TENDON3` + `BOND4`)

This feature connects an unbonded free tendon length and wall-head node in series with
the verified embedded `BOND4` bonded tail, without introducing any artificial transverse
penalty spring or spurious point load into the soil at the bond start.

## Kinematics and equilibrium

Each `TENDON3` row stores

    [head, bond_host, bond_slip]

where:

- `head` is an ordinary 2-D structural or continuum node (for example, a node on a
  `BEAM2` sheet-pile wall),
- `bond_host` is the continuum node at the start of the coupled `BOND4` chain, and
- `bond_slip` is the colocated scalar slip node owned by that `BOND4` chain.

With tendon unit axis `e = (x_bond_host - x_head) / L_free` collinear with and directed
into the first `BOND4` segment, the axial elongation of the unbonded tendon is

    Delta_free = e · (u_bond_host - u_head) + s_bond_slip

The internal force vector on `[ux_head, uy_head, ux_bond_host, uy_bond_host, s_bond_slip]`
is `N_free * [-e, +e, +1]^T`. Combined with the first `BOND4` segment at `bond_slip`:

- scalar slip equilibrium enforces `N_free = N_bond,0 - f_bond_shear,a`,
- substituting into `bond_host` gives net host force `-f_bond_shear,a * e`, so **zero**
  direct point load leaks from the unbonded tendon into the host continuum at the bond
  start; all force enters the soil solely through distributed grout bond shear.

## Pretension staging

In a series tieback created via `add_tieback_with_bond_slip(...)`:

- installation pretension `T0` is placed on `BoltSpec(free_tag, ..., pretension=T0)` so
  the free tendon ramps its prestress smoothly into the wall and bonded tail on the
  activation stage;
- the coupled `BOND4` block must have `pretension=0` (enforced by `Model.validate()`) so
  no unphysical point load is placed at the buried tail tip;
- every stage activating a `TENDON3` block must also activate its coupled `BOND4` block;
- retaining the active tieback in subsequent stages preserves committed forces without
  re-applying pretension.

## Independent verification

Run:

    PYTHONPATH=src python scripts/b5_tieback_series_benchmark.py --require-pass
    pytest -q tests/verification/test_b5_tieback_series.py

The strict `b5-tieback-series` workflow checks:

- elastic pull-out stiffness in series with shear-lag over 4, 8, 16, and 32 bonded
  segments against `K_series = (1 / k_free + 1 / (EA * lambda * tanh(lambda L_bond)))^-1`;
- lock-off pretension equilibrium and zero point-load leakage at `bond_host`;
- an inclined pretensioned tieback attached to a flexible `BEAM2` wall on elastic soil
  (staged activation, global `Fx/Fy/Mz` equilibrium, wall moment reduction, and exact
  bond-start series transfer);
- independent free-tendon steel yielding vs distributed grout bond yielding;
- JSON, HDF5, and `.ssproj` round-trip persistence.

## Deliberate limits

- plane strain only;
- straight collinear free + bonded alignment (kinked paths are rejected);
- lock-off pretension semantics (installation stage equilibrates elastically/plastically
  from `T0`, matching existing `BAR2` semantics);
- does **not** close the full RS2 Anchored Sheet Pile Wall B5 external benchmark until the
  authoritative Material 1 Young's modulus and friction angle from the official starting
  model are captured.
