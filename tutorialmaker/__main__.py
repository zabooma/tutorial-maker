"""tutorial-maker serve [--port N] [--open] | mcp | import-capcut DRAFT | capture SCRIPT [CHUNK ...]"""
import argparse


def main():
    ap = argparse.ArgumentParser(prog="tutorial-maker", description="Minimal video editor for tutorials.")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the editor (default)")
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--open", action="store_true", help="open the editor in the browser")
    s.add_argument("--projects", help="folder that holds projects")
    m = sub.add_parser("mcp", help="run the MCP server on stdio (starts the editor if needed)")
    m.add_argument("--port", type=int, default=None)
    c = sub.add_parser("import-capcut", help="convert a CapCut desktop draft folder into a new project")
    c.add_argument("draft", help="CapCut draft folder (…/com.lveditor.draft/<folder>)")
    c.add_argument("--name", help="project name (default: '<draft name> (from CapCut)')")
    c.add_argument("--voice", help="Kokoro voice for the voiceovers (default af_heart)")
    c.add_argument("--speed", type=float, default=1.0, help="speaking speed, 0.5-2.0")
    c.add_argument("--projects", help="folder that holds projects")
    k = sub.add_parser("capture", help="record the clips of a capture recipe (.json) or script (.py); see README")
    k.add_argument("script", help="capture recipe (.json) or Python capture script")
    k.add_argument("chunks", nargs="*", help="chunks to record (default: all)")
    k.add_argument("--from", dest="start_from", help="record this chunk and every later one")
    k.add_argument("--retries", type=int, default=2, help="restarts of a chunk whose renderer crashed")
    k.add_argument("--out", help="folder for the clips (default: the script's CLIPS, or clips/ beside it)")
    args = ap.parse_args()

    if args.cmd == "import-capcut":
        from . import capcut
        r = capcut.convert(args.draft, args.name, args.voice, args.speed, args.projects)
        for w in r["warnings"]:
            print("warning:", w)
        for o in r["overlaps"]:
            print("timing:", o)
        print(f"Done: {r['project']}  ({len(r['voices'])} voiceovers). Open it from the Projects menu in the editor.")
    elif args.cmd == "capture":
        import sys
        from . import capture
        try:
            run = capture.run_recipe if args.script.endswith(".json") else capture.run_script
            clips = run(args.script, args.chunks, args.start_from, args.retries, args.out,
                        emit=lambda m: print(m, flush=True))
        except capture.CaptureError as e:
            print("error:", e, file=sys.stderr)
            sys.exit(1)
        print(f"Done: {len(clips)} clips.")
    elif args.cmd == "mcp":
        from . import mcp_server
        mcp_server.main(args.port)
    else:
        from . import server
        server.serve(getattr(args, "port", None) or server.DEFAULT_PORT,
                     getattr(args, "open", False), getattr(args, "projects", None))


if __name__ == "__main__":
    main()
