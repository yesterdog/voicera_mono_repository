"""Show or change feedback-callback settings; changes apply to the next call.

    docker exec voicera_feedback_caller python fbctl.py show
    docker exec voicera_feedback_caller python fbctl.py set max_call_seconds=120 delay_seconds=10
    docker exec voicera_feedback_caller python fbctl.py set enabled=false     # pause callbacks
    docker exec voicera_feedback_caller python fbctl.py reset                 # back to .env defaults
    docker exec voicera_feedback_caller python fbctl.py recent [N]            # last N feedback records
"""

from __future__ import annotations

import json
import sys

import settings


def show() -> None:
    current = settings.all_settings()
    overrides = settings._overrides()
    for name, (env, _default, _t, lo, hi, desc) in settings.SPEC.items():
        source = "set via fbctl" if name in overrides else f"default ({env})"
        print(f"{name:<20} {str(current[name]):<8} {desc}  [{source}]")


def recent(n: int) -> None:
    recs = []
    for f in settings.DATA_DIR.glob("*/feedback.json"):
        try:
            recs.append(json.loads(f.read_text()))
        except ValueError:
            pass
    for r in sorted(recs, key=lambda r: r.get("created_at", 0), reverse=True)[:n]:
        events = [e.get("event") for e in r.get("status_events", [])]
        print(f"{r['session_id'][:8]}  to={r.get('to')}  after_call={r.get('source_call_sid')}  "
              f"feedback_given={r.get('feedback_given')}  end={r.get('end_reason') or r.get('error') or 'pending'}")
        print(f"          status={events}  feedback={r.get('feedback_text')!r}")


def main(argv: list[str]) -> None:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "show":
            show()
        elif cmd == "set":
            changes = dict(a.split("=", 1) for a in args if "=" in a)
            if not changes:
                sys.exit("usage: fbctl.py set name=value [name=value ...]")
            settings.update(changes)
            show()
        elif cmd == "reset":
            settings.reset(args or None)
            show()
        elif cmd == "recent":
            recent(int(args[0]) if args else 5)
        else:
            sys.exit(f"unknown command {cmd!r}\n{__doc__}")
    except ValueError as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main(sys.argv[1:])
