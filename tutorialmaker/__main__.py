"""tutorial-maker serve [--port N] [--open] | mcp | capture SCRIPT [CHUNK ...]"""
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
    k = sub.add_parser("capture", help="record the clips of a capture recipe (.json) or script (.py); see README")
    k.add_argument("script", help="capture recipe (.json) or Python capture script")
    k.add_argument("chunks", nargs="*", help="chunks to record (default: all)")
    k.add_argument("--from", dest="start_from", help="record this chunk and every later one")
    k.add_argument("--retries", type=int, default=2, help="restarts of a chunk whose renderer crashed")
    k.add_argument("--out", help="folder for the clips (default: the script's CLIPS, or clips/ beside it)")
    args = ap.parse_args()

    if args.cmd == "capture":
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
