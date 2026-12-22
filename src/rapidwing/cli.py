"""Command-line interface for RapidWing (`rapidwing generate | validate | sweep | optimize | report | export`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from rapidwing.cad.step_exporter import build123d_available, export_wing_step
from rapidwing.cad.stl_builder import export_combined_stl, export_wing_stls
from rapidwing.cfd.rapidfoam_adapter import generate_case
from rapidwing.cfd.runner import CaseRunner, LocalRunner, SlurmRunner, SshSlurmRunner
from rapidwing.cfd.screen_2d import run_2d_screen
from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.optimize.container import ContainerEnv, export_step_in_container
from rapidwing.optimize.driver import OptimizationDriver
from rapidwing.optimize.report import generate_study_report
from rapidwing.schema import StudyConfig


def _parse_overrides(raw_pairs: list[str] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in raw_pairs or []:
        if "=" not in item:
            raise ValueError(f"Invalid --set override {item!r}; expected key=value")
        k, v = item.split("=", 1)
        out[k.strip()] = float(v.strip())
    return out


def _cmd_validate(args: argparse.Namespace) -> int:
    study = StudyConfig.from_json(args.study)
    study.check_design_space()
    params = _parse_overrides(args.set)
    design = study.build_design(params)
    try:
        geom = build_wing_geometry(design)
    except ValueError as exc:  # e.g. a slot gap no flap position can reach
        print(f"Design: {design.name} (hash={design.content_hash()})")
        print(f"Status: INVALID\n  [FAIL:geometry] {exc}")
        return 1
    res = validate_wing_geometry(geom, study.constraints)

    print(f"Design: {design.name} (hash={design.content_hash()})")
    print(f"Status: {'VALID' if res.valid else 'INVALID'}")
    for k, v in sorted(res.metrics.items()):
        print(f"  {k}: {v:.3f}")
    if not res.valid:
        for v in res.violations:
            print(f"  [FAIL:{v.code}] {v.message}")
        return 1
    return 0


def _cmd_generate(args: argparse.Namespace) -> int:
    study = StudyConfig.from_json(args.study)
    params = _parse_overrides(args.set)
    design = study.build_design(params, name=args.name)
    geom = build_wing_geometry(design)
    res = validate_wing_geometry(geom, study.constraints)

    if not res.valid and not args.force:
        print(f"Pre-CFD validation FAILED: {res.summary}", file=sys.stderr)
        return 1

    out_dir = Path(args.out)
    stl_dir = out_dir / "stl"
    stl_paths, reports = export_wing_stls(geom, stl_dir, verify=True)

    print(f"Generated {len(stl_paths)} watertight per-part STLs in {stl_dir}:")
    for part, rep in reports.items():
        print(
            f"  {part:12s}: {rep.n_triangles:6d} tris, open={rep.open_edges}, "
            f"vol={rep.signed_volume*1e6:.2f} cm^3"
        )

    if args.combined:
        comb_path, comb_rep = export_combined_stl(geom, out_dir / f"{design.name}_combined.stl")
        print(
            f"  combined    : {comb_path} ({comb_rep.n_triangles} tris, "
            f"open={comb_rep.open_edges}, vol={comb_rep.signed_volume*1e6:.2f} cm^3)"
        )

    if args.build_case:
        case_dir = out_dir / "case"
        generate_case(
            design,
            study.cfd,
            stl_paths,
            case_dir,
            project_dir=out_dir,
            fidelity=args.fidelity,
            reconstruct=args.reconstruct,
            case_name=design.name,
        )
        print(f"Generated RapidFOAM case in {case_dir}")

    return 0


def _cmd_sweep(args: argparse.Namespace) -> int:
    study = StudyConfig.from_json(args.study)
    base_params = _parse_overrides(args.set)
    values = [float(tok.strip()) for tok in args.values.split(",") if tok.strip()]
    if not values:
        raise ValueError("--values must contain at least one numeric value")

    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, object]] = []
    manifest_path = out_root / "sweep_manifest.json"

    def _record(entry: dict[str, object]) -> None:
        # Written after every point, so an interrupted sweep still lists the jobs it submitted.
        manifest.append(entry)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    runner = None
    if args.run == "local":
        runner = LocalRunner()
    elif args.run == "slurm":
        runner = SlurmRunner(exclude=study.cfd.slurm.get("exclude"))

    for idx, val in enumerate(values):
        params = dict(base_params)
        params[args.param] = val
        tag = f"pt{idx:02d}_{args.param.replace('.', '_')}_{val:g}".replace("-", "m")
        design = study.build_design(params, name=tag)

        entry: dict[str, object] = {
            "index": idx,
            "name": tag,
            "param": args.param,
            "value": val,
            "hash": design.content_hash(),
        }
        try:
            geom = build_wing_geometry(design)
            vres = validate_wing_geometry(geom, study.constraints)
        except Exception as exc:
            entry["valid"] = False
            entry["error"] = str(exc)
            _record(entry)
            print(f"[{tag}] INVALID ({exc})")
            continue

        entry["valid"] = vres.valid
        entry["metrics"] = vres.metrics
        if not vres.valid:
            entry["violations"] = [v.message for v in vres.violations]
            _record(entry)
            print(f"[{tag}] INVALID: {vres.summary}")
            continue

        pt_dir = out_root / tag
        stl_paths, _reps = export_wing_stls(geom, pt_dir / "stl", verify=True)
        entry["stl_dir"] = str(pt_dir / "stl")

        if args.build_cases or runner is not None:
            case_dir = pt_dir / "case"
            generate_case(
                design,
                study.cfd,
                stl_paths,
                case_dir,
                project_dir=pt_dir,
                fidelity=args.fidelity,
                reconstruct=args.reconstruct,
                case_name=tag,
            )
            entry["case_dir"] = str(case_dir)
            if runner is not None:
                handle = runner.submit(case_dir)
                entry["job_id"] = handle.job_id
                print(f"[{tag}] SUBMITTED (job_id={handle.job_id})")
            else:
                print(f"[{tag}] VALID -> case built at {case_dir}")
        else:
            print(f"[{tag}] VALID -> STLs exported to {pt_dir / 'stl'}")

        _record(entry)

    print(f"Wrote sweep manifest: {manifest_path}")
    return 0


_CONTAINER_HELP = (
    "Apptainer image (.sif or sandbox dir) providing libraries the host lacks (BoTorch, build123d); "
    "default $RAPIDWING_CONTAINER"
)


def _cmd_export(args: argparse.Namespace) -> int:
    study = StudyConfig.from_json(args.study)
    params = _parse_overrides(args.set)
    design = study.build_design(params, name=args.name)
    geom = build_wing_geometry(design)
    res = validate_wing_geometry(geom, study.constraints)
    if not res.valid and not args.force:
        print(f"Pre-CFD validation FAILED: {res.summary}", file=sys.stderr)
        return 1

    container = ContainerEnv.resolve(args.container)
    if not build123d_available() and container is not None:
        out_path = export_step_in_container(container, study, params, design.name, args.step)
    else:
        out_path = export_wing_step(geom, args.step)
    print(f"Exported smooth NURBS STEP assembly to {out_path}")
    return 0


def _cmd_optimize(args: argparse.Namespace) -> int:
    study = StudyConfig.from_json(args.study)
    runner: CaseRunner
    if args.runner == "local":
        runner = LocalRunner()
    elif args.runner == "slurm":
        runner = SlurmRunner(exclude=study.cfd.slurm.get("exclude"))
    elif args.runner == "ssh":
        if not args.ssh_host or not args.ssh_user or not args.ssh_remote_root:
            raise ValueError("--runner ssh requires --ssh-host, --ssh-user, and --ssh-remote-root")
        from rapidfoam.web.ssh_client import ClusterSSHClient

        client = ClusterSSHClient()
        client.connect(
            host=args.ssh_host,
            username=args.ssh_user,
            key_path=args.ssh_key,
            port=args.ssh_port,
        )
        runner = SshSlurmRunner(
            client,
            # Trial names repeat between studies, so each study gets its own remote folder.
            remote_cases_root=f"{args.ssh_remote_root.rstrip('/')}/{Path(args.out).resolve().name}",
            exclude=study.cfd.slurm.get("exclude"),
        )
    else:
        raise ValueError(f"Unsupported runner {args.runner!r}")

    container = ContainerEnv.resolve(args.container)
    with OptimizationDriver(
        study,
        args.out,
        runner,
        sampler=args.sampler,
        seed=args.seed,
        poll_interval_s=args.poll_interval,
        container=container,
    ) as driver:
        print(
            f"Starting study {study.study_name!r} (sampler={driver.active_proposer.name}, "
            f"dispatch={study.optimization.dispatch}, max_concurrent={study.optimization.max_concurrent})"
        )
        explore = driver.run_exploration(n_trials=args.n_trials)
        print(f"Stage 1 exploration complete: {len(explore)} total rows recorded")

        if args.verify:
            ver, corr = driver.run_verification()
            print(
                f"Stage 2 verification complete: {len(ver)} trials "
                f"(Spearman DF rho={corr.get('spearman_downforce')})"
            )

        if args.multipoint:
            mp = driver.run_multipoint_verification()
            print(f"Stage 2 multi-point check complete ({len(mp)} off-design evaluations)")

    summary = generate_study_report(
        study,
        args.out,
        export_winners=True,
        export_step=args.export_step,
        container=container,
    )
    print(
        f"Report written to {summary['files']['report_md']} "
        f"(Pareto={summary['pareto_count']}, HV={summary['hypervolume_2d']:.1f})"
    )
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    study = StudyConfig.from_json(args.study)
    summary = generate_study_report(
        study,
        args.run_dir,
        export_winners=not args.no_winners,
        export_step=args.export_step,
        container=ContainerEnv.resolve(args.container),
    )
    print(f"Pareto report written: {summary['files']['report_md']}")
    print(f"Pareto SVG plot:       {summary['files']['pareto_svg']}")
    print(f"Pareto count:          {summary['pareto_count']} (HV={summary['hypervolume_2d']:.1f})")
    return 0


def _cmd_screen2d(args: argparse.Namespace) -> int:
    study = StudyConfig.from_json(args.study)
    results, lifted = run_2d_screen(
        study,
        args.out,
        n_samples=args.n_samples,
        seed=args.seed,
        run_local=args.run_local,
        aoa_upper_margin_deg=args.aoa_margin_deg,
    )
    print(f"Stage 0 2D screen generated {len(results)} cases in {args.out}")
    print(f"Lifted 3D bounds (+{args.aoa_margin_deg:g} deg upper AoA margin):")
    for k, (lo, hi) in sorted(lifted.items()):
        print(f"  {k:22s}: [{lo:.4f}, {hi:.4f}]")
    return 0


def _cmd_studio(args: argparse.Namespace) -> int:
    from rapidwing.web.app import run_studio

    run_studio(host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rapidwing",
        description="Parametric FSAE/FSG multi-element wing CAD & CFD optimization CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Run <10 ms pre-CFD geometry & rules validation")
    p_val.add_argument("study", help="Path to study.json")
    p_val.add_argument("--set", action="append", help="Override parameter (key=value)")
    p_val.set_defaults(func=_cmd_validate)

    p_gen = sub.add_parser("generate", help="Generate watertight per-part STLs (and optional RapidFOAM case)")
    p_gen.add_argument("study", help="Path to study.json")
    p_gen.add_argument("--out", required=True, help="Output directory")
    p_gen.add_argument("--name", default=None, help="Override design/case name")
    p_gen.add_argument("--set", action="append", help="Override parameter (key=value)")
    p_gen.add_argument("--combined", action="store_true", help="Also write zero-overlap combined multi-region STL")
    p_gen.add_argument("--build-case", action="store_true", help="Generate RapidFOAM OpenFOAM case")
    p_gen.add_argument("--fidelity", default=None, choices=["fast", "standard", "fine"])
    p_gen.add_argument("--reconstruct", default="none", choices=["none", "latest", "all"])
    p_gen.add_argument("--force", action="store_true", help="Export even if pre-CFD validation fails")
    p_gen.set_defaults(func=_cmd_generate)

    p_sw = sub.add_parser("sweep", help="Generate (and optionally run) a 1D parameter sweep")
    p_sw.add_argument("study", help="Path to study.json")
    p_sw.add_argument("--param", required=True, help="Design variable name (e.g. flap2.aoa_deg)")
    p_sw.add_argument("--values", required=True, help="Comma-separated numeric sweep values")
    p_sw.add_argument("--out", required=True, help="Output sweep root directory")
    p_sw.add_argument("--set", action="append", help="Base parameter override (key=value)")
    p_sw.add_argument("--build-cases", action="store_true", help="Build RapidFOAM cases for valid points")
    p_sw.add_argument("--fidelity", default=None, choices=["fast", "standard", "fine"])
    p_sw.add_argument("--reconstruct", default="none", choices=["none", "latest", "all"])
    p_sw.add_argument("--run", default=None, choices=["local", "slurm"], help="Optionally submit cases")
    p_sw.set_defaults(func=_cmd_sweep)

    p_exp = sub.add_parser("export", help="Export smooth NURBS SolidWorks .step via optional build123d")
    p_exp.add_argument("study", help="Path to study.json")
    p_exp.add_argument("--step", required=True, help="Output .step file path")
    p_exp.add_argument("--name", default=None, help="Override assembly name")
    p_exp.add_argument("--set", action="append", help="Override parameter (key=value)")
    p_exp.add_argument("--force", action="store_true", help="Export even if pre-CFD validation fails")
    p_exp.add_argument("--container", default=None, help=_CONTAINER_HELP)
    p_exp.set_defaults(func=_cmd_export)

    p_opt = sub.add_parser("optimize", help="Run closed-loop multi-objective BO (Sobol -> qLogNEHVI/Optuna)")
    p_opt.add_argument("study", help="Path to study.json")
    p_opt.add_argument("--out", required=True, help="Study run workspace directory")
    p_opt.add_argument("--runner", default="slurm", choices=["local", "slurm", "ssh"])
    p_opt.add_argument("--sampler", default="auto", choices=["auto", "qlognehvi", "optuna", "scipy"])
    p_opt.add_argument("--n-trials", type=int, default=None, help="Override total Stage 1 CFD budget")
    p_opt.add_argument("--seed", type=int, default=42)
    p_opt.add_argument("--poll-interval", type=float, default=15.0)
    p_opt.add_argument("--verify", action="store_true", help="Run Stage 2 top-K verification after Stage 1")
    p_opt.add_argument(
        "--multipoint",
        action="store_true",
        help="Run Stage 2 off-design check (DRS-open for rear wing, braking-dive for front wing)",
    )
    p_opt.add_argument("--export-step", action="store_true", help="Export SolidWorks .step for winners")
    p_opt.add_argument("--container", default=None, help=_CONTAINER_HELP)
    p_opt.add_argument("--ssh-host", default=None)
    p_opt.add_argument("--ssh-user", default=None)
    p_opt.add_argument("--ssh-key", default=None)
    p_opt.add_argument("--ssh-port", type=int, default=22)
    p_opt.add_argument("--ssh-remote-root", default=None)
    p_opt.set_defaults(func=_cmd_optimize)

    p_rep = sub.add_parser("report", help="Generate Pareto CSV, iso-lap-time SVG, and winner bundle")
    p_rep.add_argument("study", help="Path to study.json")
    p_rep.add_argument("--run-dir", required=True, help="Completed or in-progress study directory")
    p_rep.add_argument("--export-step", action="store_true", help="Export SolidWorks .step for winners")
    p_rep.add_argument("--no-winners", action="store_true", help="Skip exporting winner CAD files")
    p_rep.add_argument("--container", default=None, help=_CONTAINER_HELP)
    p_rep.set_defaults(func=_cmd_report)

    p_2d = sub.add_parser("screen2d", help="Stage 0 2D Gmsh + OpenFOAM pre-screener with 3D AoA margin lifter")
    p_2d.add_argument("study", help="Path to study.json")
    p_2d.add_argument("--out", required=True, help="Output directory for 2D cases and lifted bounds")
    p_2d.add_argument("--n-samples", type=int, default=32)
    p_2d.add_argument("--seed", type=int, default=42)
    p_2d.add_argument("--run-local", action="store_true", help="Execute OpenFOAM Allrun locally per 2D case")
    p_2d.add_argument("--aoa-margin-deg", type=float, default=8.0, help="3D low-AR downwash AoA margin (deg)")
    p_2d.set_defaults(func=_cmd_screen2d)

    p_st = sub.add_parser("studio", help="Launch RapidWing Web Studio (port 8001)")
    p_st.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_st.add_argument("--port", type=int, default=8001, help="Bind port (default: 8001)")
    p_st.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    p_st.set_defaults(func=_cmd_studio)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
