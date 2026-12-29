"""idle-code serve | probe | ticket <project> <text>"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess

from . import budget, claude, config, db, walls


def serve(cfg: config.Config) -> None:
    import uvicorn

    from .engine import Engine
    from .web import create_app
    from . import helper

    engine = Engine(cfg)
    app = create_app(engine)
    # The helper: only on idle-code's container network, for its own runs (SPEC.md §11).
    helper_host = walls.helper_host(cfg)
    if helper_host:
        engine.helper.url = f"http://{helper_host}:{walls.HELPER_PORT}"
    engine.start()

    async def open_doors():
        """What other projects' containers may use of this PC (walls.DOORS), each on its own network only. Docker may
        still be starting when this does (at boot), so it looks again for a while."""
        opened = {}
        for _ in range(20):
            for h, d in await asyncio.to_thread(walls.doors, cfg):
                if (h, d["port"]) not in opened:
                    server = uvicorn.Server(uvicorn.Config(helper.create_door_app(d), host=h, port=d["port"], log_level="warning"))
                    opened[h, d["port"]] = asyncio.create_task(server.serve())
            await asyncio.sleep(30)
        await asyncio.gather(*opened.values())

    async def main():
        servers = [uvicorn.Server(uvicorn.Config(app, host=h, port=cfg.port, log_level="warning")) for h in cfg.hosts]
        if helper_host:
            servers.append(uvicorn.Server(uvicorn.Config(helper.create_helper_app(engine.helper), host=helper_host,
                                                         port=walls.HELPER_PORT, log_level="warning")))
        await asyncio.gather(*(s.serve() for s in servers), open_doors())

    asyncio.run(main())


def main() -> None:
    ap = argparse.ArgumentParser(prog="idle-code")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="Run the page and the scheduler")
    sub.add_parser("probe", help="Read idle-code's account usage now")
    t = sub.add_parser("ticket", help="Lodge a ticket from the command line")
    t.add_argument("project")
    t.add_argument("text")
    s = sub.add_parser("service", help="Run a project's service in its container (its systemd unit runs this)")
    s.add_argument("project")
    s.add_argument("name")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    if args.cmd == "service":                  # projects/<slug>/commands.toml's [services.<name>]: becomes docker run
        p = cfg.projects[args.project]
        subprocess.run(["docker", "rm", "-f", walls.service_container(p, args.name)], capture_output=True)
        if walls.commands(p.slug)["run"][args.name].get("claude"):     # docker passes it on from here (walls.service_args)
            os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = claude.token(cfg)
        os.execvp("docker", walls.service_args(cfg, p, args.name))
    db.init(list(cfg.projects))
    if args.cmd == "serve":
        serve(cfg)
    elif args.cmd == "probe":
        p = next(iter(cfg.projects.values()))
        r = claude.probe(cfg, p)
        if r:
            db.add_reading(r)
        print(json.dumps({"reading": r, **budget.status(cfg)}, indent=2, default=str))
    elif args.cmd == "ticket":
        tid = db.new_thread(args.project)
        db.add_message(tid, "me", args.text)
        print(f"#{tid} lodged (picked up by the running service)")
