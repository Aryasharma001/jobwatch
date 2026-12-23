"""Command line entry: `python run.py` (or `python -m jobwatch`). Starts the local web app and opens your browser."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser

from . import engine, notify, paths
from .models import FAMILIES

DEFAULT_PORT = 8765


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="jobwatch", description="Finds every new software job, scores it for you, alerts you, "
                                 "and helps fill the application in your own browser.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="port for the local web page (default %(default)s)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    ap.add_argument("--insecure", action="store_true",
                    help="skip HTTPS certificate checks for the read-only public job feeds (only if your network breaks them)")
    ap.add_argument("--once", action="store_true", help="run one check of your watchlist, print a summary and exit")
    ap.add_argument("--market", action="store_true", help="with --once: also sweep the whole market (slower)")
    ap.add_argument("--test-alert", action="store_true", help="send a test alert (sound + popup) and exit")
    ap.add_argument("--setup-cli", action="store_true", help="answer the first-run questions in the terminal instead of the browser")
    return ap


def _ask(q: str, default: str = "") -> str:
    v = input(f"{q}" + (f" [{default}]" if default else "") + ": ").strip()
    return v or default


def setup_cli() -> None:
    p = engine.load_profile()
    print("\nA few questions so jobwatch knows what to look for.\n")
    p.current_title = _ask("Your current role or title", p.current_title)
    try:
        p.yoe = float(_ask("Years of experience", str(p.yoe)))
    except ValueError:
        pass
    emp = _ask("Where have you worked? (comma separated, optional; only used to favour similar industries)", ", ".join(p.past_employers))
    p.past_employers = [x.strip()[:80] for x in emp.split(",") if x.strip()][:20]
    print("Areas: " + ", ".join(FAMILIES))
    fams = [f.strip().lower() for f in _ask("Which areas do you want (comma separated)", ",".join(p.families)).split(",")]
    p.families = engine.clean_families(fams)
    p.locations = [x.strip() for x in _ask("Locations (comma separated)", ", ".join(p.locations)).split(",") if x.strip()] or ["India"]
    p.allow_remote = _ask("Include remote jobs? (y/n)", "y" if p.allow_remote else "n").lower().startswith("y")
    mode = _ask("Auto-apply mode: off, review (fill the form, you click Submit) or auto", engine.auto_mode(p)).lower()
    engine.set_auto_mode(p, mode if mode in ("off", "review", "auto") else "off")
    engine.save_profile(p)
    try:
        api = engine.apply_api()
        a = api.load_answers() or {}
        typed = {}
        for key, label in (("first_name", "First name"), ("last_name", "Last name"), ("email", "Email"),
                           ("phone", "Phone with country code"), ("city", "Current city")):
            typed[key] = _ask(label, str(a.get(key) or ""))
        while True:
            r = _ask("Full path to your resume (PDF), or press Enter to skip", str(a.get("resume_path") or "")).strip('"').strip("'")
            if not r or os.path.isfile(os.path.expanduser(r)):
                typed["resume_path"] = r
                break
            print("   That file was not found. Drag the file into this window to paste its path.")
        typed["yoe"], typed["current_title"] = p.yoe, p.current_title
        from .apply import answers as answers_mod
        with answers_mod.LOCK:
            a = api.load_answers() or {}
            a.update(typed)
            api.save_answers(a)
    except Exception as e:
        print(f"(could not save application answers: {type(e).__name__}. Use the Profile page in the app.)")
    print(f"\nSaved in {paths.home()}. Start the app with: python run.py\n")


def _open_store():
    from .db import Store
    return Store()


def _apply_saved_settings(store, insecure_flag: bool) -> None:
    from . import net
    if insecure_flag:
        store.set_setting("insecure", True)
    net.set_insecure(bool(store.get_setting("insecure", False)))
    if not bool(store.get_setting("os_alerts", True)):
        notify.OS_ENABLED = False


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if args.setup_cli:
        setup_cli()
        return 0
    if args.test_alert:
        notify.OS_ENABLED = True
        notify.notify("jobwatch test alert", "If you can see and hear this, alerts work.", True, "This is a test alert.")
        print("Sent a test alert. You should hear a sound and see a popup within a few seconds.")
        time.sleep(8)
        return 0
    store = _open_store()
    _apply_saved_settings(store, args.insecure)
    engine.migrate_pacing(store)
    if args.once:
        engine.RECOVER_ORPHANS = False       # a running jobwatch may own the QUEUED rows of its own waiting jobs
        profile = engine.load_profile()
        results = [engine.run_watch_cycle(store, profile)]
        if args.market:
            results.append(engine.run_market_sweep(store, profile))
        for r in results:
            print(r.summary())
            for m in r.error_messages:
                print("   problem:", m)
        if not engine.APPLY.wait_idle(0.1):
            print("Waiting for applications in progress to finish (Ctrl-C to stop waiting)...")
            engine.APPLY.wait_idle(3600)
        return 1 if any(r.errors and not r.fetched for r in results) else 0

    from .scheduler import Scheduler
    from .web.server import App, make_server
    sched = Scheduler(store)
    app = App(store, sched)
    try:
        srv = make_server(app, args.port)
    except OSError as e:
        print(f"Could not start the local web page on port {args.port}: {e}. Try --port 9000.")
        return 2
    url = f"http://127.0.0.1:{srv.server_address[1]}/"

    def preflight():
        from . import net
        try:
            app.network = net.preflight()
            if not app.network[0]:
                store.log_event("warn", app.network[1])
        except Exception:
            pass
    threading.Thread(target=preflight, daemon=True).start()
    engine.recover_interrupted(store)        # jobs a previous run left QUEUED were never started: release them before anything queues
    engine.ext_startup(store)                # the extension gets a few minutes to show up before its jobs are rerouted
    sched.start(run_immediately=engine.profile_exists())
    print(f"jobwatch is running at {url}   (Ctrl-C to stop)")
    print(f"Your data lives in {paths.home()}")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        sched.stop()
        engine.APPLY.stop()
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
