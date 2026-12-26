# SPDX-License-Identifier: Apache-2.0
"""Local command line entry point for explicitly configured processes."""
import argparse
import importlib
import json
import sys
from pathlib import Path
from . import ambition
from .config_loader import add_three_layer_cli_arguments
from .runtime_backend import LocalRuntimeBackend, RuntimeErrorDetail, RUNTIMES, initialize_workspace

# Skeleton subsystems own their argument parsers (config-json < input-json < --set);
# `pwos <name> ...` forwards the remaining arguments unchanged to `<module>.main(argv)`.
DELEGATED_COMMANDS = {
    'cockpit-v2': 'cockpit_v2_runtime',
    'decision-cmd': 'decision_cmd_engine',
    'tranche-binpack': 'tranche_binpack',
    'calibrator': 'self_evolution_calibrator',
    'machine-sync': 'machine_sync',
    'code-graph': 'code_graph',
    'self-evolution': 'self_evolution_loop',
    'zero-hardcoding-lint': 'zero_hardcoding_lint',
    'resource-mirror': 'resource_mirror',
    'cmd': 'pwos_cmd',
    'isolated-seat': 'isolated_seat',
    'learn': 'learn_engine',
    'pattern-extract': 'pattern_extract',
    'template-gen': 'template_generator',
    'artifact-studio': 'artifact_studio',
}


def _delegate(argv):
    module = importlib.import_module(f'.{DELEGATED_COMMANDS[argv[0]]}', __package__)
    if not hasattr(module, 'main'):
        print(json.dumps({'status': 'blocked', 'reason': f'{argv[0]} has no command line entry'}), file=sys.stderr)
        return 2
    return module.main(argv[1:])


def _wait_decision(args):
    from .domain_cmd_store import DomainStoreError, load_config, wait_for_new_decision

    keys = ('after_seq', 'kind', 'timeout', 'poll_seconds', 'once')
    flags = {key: getattr(args, key) for key in keys if getattr(args, key) is not None}
    pairs = ['wait_decision=' + json.dumps(flags)] if flags else []
    if args.store_root is not None:
        pairs.append('defaults.store_dir=' + json.dumps(args.store_root))
    cfg = load_config(args.config_json, args.input_json, [*pairs, *args.manual_set])
    settings = cfg.get('wait_decision')
    if not isinstance(settings, dict) or set(settings) != set(keys):
        raise DomainStoreError('DECISION_WAIT_INVALID')
    defaults = cfg.get('defaults')
    directory = defaults.get('store_dir') if isinstance(defaults, dict) else None
    if not isinstance(directory, str) or not directory.strip():
        raise DomainStoreError('STORE_ROOT_INVALID')
    result = wait_for_new_decision(args.root / directory, **settings)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['decision'] is not None else 3


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in DELEGATED_COMMANDS:
        return _delegate(raw)
    parser = argparse.ArgumentParser(
        prog='pwos',
        epilog='Skeleton subsystems: ' + ', '.join(sorted(DELEGATED_COMMANDS)) + ' (run `pwos <name> -h`).',
    )
    parser.add_argument('--root', type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init')
    commands.add_parser('doctor')
    commands.add_parser('attach-external')
    server = commands.add_parser('serve')
    add_three_layer_cli_arguments(server)
    server.add_argument('--port', type=int, default=8765)
    wait = commands.add_parser('wait-decision', help='Wait for the next verified decision ledger entry')
    add_three_layer_cli_arguments(wait)
    wait.add_argument('--store-root', help='Decision ledger directory, relative to --root or absolute')
    wait.add_argument('--after-seq', help='Exclusive sequence cursor, or auto to start at the current tail')
    wait.add_argument('--kind', help='choice, resolved or any')
    wait.add_argument('--timeout', type=float, help='Seconds to wait, zero waits indefinitely')
    wait.add_argument('--poll-seconds', type=float)
    wait.add_argument('--once', action='store_true', default=None, help='Check a single verified snapshot')
    run = commands.add_parser('run')
    run.add_argument('runtime', choices=RUNTIMES)
    run.add_argument('--task-file', type=Path)
    run.add_argument('--model')
    run.add_argument('--effort')
    run.add_argument('--mode', choices=['task','terminal'], default='task')
    run.add_argument('--submission-id')
    status = commands.add_parser('status')
    status.add_argument('run_id', nargs='?')
    for name in ('collect','close'):
        commands.add_parser(name).add_argument('run_id')
    terminal_input = commands.add_parser('input')
    terminal_input.add_argument('run_id')
    hook = commands.add_parser('hook')
    hook.add_argument('action', choices=['run'])
    hook.add_argument('--input', type=Path, required=True)
    ambition.add_arguments(commands.add_parser('ambition', description=ambition.__doc__))
    args = parser.parse_args(argv)
    if args.command == 'ambition':
        # A brief reads only the files its task declares: no workspace, provider or backend is created.
        code, line = ambition.execute(args.root, args.task, args.upstream_skill, args.upstream_license)
        ambition.emit(line)
        return code
    try:
        if args.command == 'init':
            result = initialize_workspace(args.root)
        elif args.command == 'wait-decision':
            return _wait_decision(args)
        elif args.command == 'serve':
            from .web import serve
            serve(args.root, args.port, config_json=args.config_json, input_json=args.input_json,
                  set_pairs=args.manual_set)
            return 0
        else:
            backend = LocalRuntimeBackend(args.root)
            if args.command == 'doctor':
                result = {name: backend.probe(name) for name in RUNTIMES}
            elif args.command == 'attach-external':
                result = backend.attach_external()
            elif args.command == 'run':
                prompt = args.task_file.read_text(encoding='utf-8') if args.task_file else sys.stdin.read()
                result = backend.launch(args.runtime, prompt, model=args.model, effort=args.effort, mode=args.mode, submission_id=args.submission_id)
            elif args.command == 'status':
                result = backend.observe(args.run_id) if args.run_id else backend.list_runs()
            elif args.command == 'input':
                result = backend.terminal_input(args.run_id, sys.stdin.buffer.read().decode('utf-8'))
            elif args.command == 'collect':
                result = backend.collect(args.run_id)
            elif args.command == 'close':
                result = backend.close(args.run_id)
            else:
                from .local_gate import invoke_hook
                result = invoke_hook(args.root, args.input)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({'status':'blocked','reason':str(exc)}), file=sys.stderr)
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
