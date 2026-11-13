"""Framed worker protocol backed by the Python year runtime."""
import argparse
import sys

from python_worker import PythonWorker
from source_sync import SyncError
from sync_coordinator import worker_main


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--tool', required=True)
    parser.add_argument('--year', required=True)
    parser.add_argument('--location', choices=('local', 'remote'), required=True)
    parser.add_argument('--readonly', action='store_true')
    args = parser.parse_args()
    return worker_main(args, worker_factory=lambda root, tool, year, readonly:
                       PythonWorker(root, tool, year, readonly, location=args.location))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (SyncError, OSError, ValueError) as exc:
        print(f'Worker failed: {exc}', file=sys.stderr)
        sys.exit(1)
