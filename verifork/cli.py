"""CLI entry point for VeriFork (`verifork check`, `verifork run`, `verifork serve`)."""

from __future__ import annotations

import argparse
import sys

from verifork.config import load_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="verifork",
        description="VeriFork: Anti-Cheating Evolutionary Code Optimization Agent on Archil",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Run Archil connectivity and end-to-end smoke check")
    p_check.add_argument("--mock", action="store_true", help="Run against local mock backend")
    p_check.add_argument(
        "--base-image",
        default=None,
        help="Optional OCI base_image to test (default: Archil default image)",
    )
    p_check.add_argument(
        "--probe-images",
        nargs="*",
        default=None,
        help="Extra base_image values to probe for Python/pytest/numpy/network support",
    )
    p_check.add_argument(
        "--keep-disks",
        action="store_true",
        help="Keep smoke judge-disk and artifacts-disk instead of deleting them at the end",
    )

    p_run = sub.add_parser("run", help="Run multi-generation evolutionary optimization")
    p_run.add_argument("--task", default="spatial_kernel", help="Task name under tasks/")
    p_run.add_argument("--generations", type=int, default=2, help="Number of evolution generations")
    p_run.add_argument("--branches", type=int, default=4, help="Parallel fork branches per generation")
    p_run.add_argument("--rounds", type=int, default=7, help="Interleaved AB/BA timing rounds on judge-disk (>=3)")
    p_run.add_argument("--run-id", default=None, help="Optional explicit run ID")
    p_run.add_argument("--mock", action="store_true", help="Use local mock backend & mock agent")
    p_run.add_argument("--mock-llm", action="store_true", help="Use mock agent while keeping real Archil backend")
    p_run.add_argument("--keep-judge-disk", action="store_true", help="Keep ephemeral judge-disk after run")

    p_serve = sub.add_parser("serve", help="Start VeriFork web visualization dashboard (Phase 4)")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)

    args = parser.parse_args(argv)
    cfg = load_config()

    if args.command == "check":
        from verifork.smoke import run_smoke

        return run_smoke(
            use_mock=args.mock,
            base_image=args.base_image or cfg.archil_base_image,
            probe_images=args.probe_images,
            keep_disks=args.keep_disks,
        )

    if args.command == "run":
        if args.rounds < 3:
            parser.error("--rounds must be >= 3 for statistically valid AB/BA timing")
        from verifork.engine import EvolutionEngine

        engine = EvolutionEngine(
            cfg=cfg,
            use_mock=args.mock,
            use_mock_llm=args.mock_llm,
            bench_rounds=args.rounds,
            keep_judge_disk=args.keep_judge_disk,
        )
        state = engine.run(
            task_name=args.task,
            generations=args.generations,
            branches=args.branches,
            run_id=args.run_id,
        )
        forked_nodes = [n for n in state.nodes if n.generation > 0]
        if forked_nodes and all(n.status.value == "ERROR" for n in forked_nodes):
            print("[ERROR] All forked branches terminated in ERROR state.", file=sys.stderr)
            return 1
        return 0

    if args.command == "serve":
        from verifork.server import run_server

        print(f"Starting VeriFork Dashboard at http://{args.host}:{args.port} (runs_dir={cfg.runs_dir})")
        run_server(host=args.host, port=args.port, cfg=cfg)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
