import argparse
import asyncio
import os
import signal
import time
from importlib.metadata import version
from pathlib import Path

from .runtime import Database, Runtime


async def serve(runtime: Runtime, stop: asyncio.Event) -> None:
    runtime.store.identity()
    print("Local runtime ready (network disabled)", flush=True)
    await stop.wait()


async def run(path: Path) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit("Use a private data directory owned by this user (mode 0700).")
    store = Database(path / "state.sqlite")
    try:
        await serve(Runtime(store, time.monotonic), stop)
    finally:
        store.db.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=version("bluadio"))
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        / "bluadio",
    )
    parser.add_argument("action", choices=["serve"])
    args = parser.parse_args()
    os.umask(0o077)
    asyncio.run(run(args.data_dir))
