"""Ordinary Codex: resolve a name-only spawn receipt from the typed local event index."""

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from .contracts import decode
from .session import digest


def started_agents(thread, pending):
    """Fetch payloads only for the exact parent turns and calls still awaiting an ID."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    path = home / "thread_history_1.sqlite"
    if not home.is_absolute():
        return {}
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            return {}
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            db.create_function("awaited", 2, lambda turn, call: (digest(turn), digest(call)) in pending)
            rows = db.execute(
                "SELECT turn_id, item_id, item_json FROM thread_items "
                "WHERE thread_id=? AND item_type='subAgentActivity' AND awaited(turn_id, item_id)", (thread,))
            agents = {}
            for turn, call, raw in rows:
                item = decode(raw)
                if item.get("kind") != "started":
                    continue
                key = digest(turn), digest(call)
                agent = item.get("agentThreadId")
                if (item.get("type") != "subAgentActivity" or item.get("id") != call or agent == thread
                        or not isinstance(agent, str) or not agent.strip() or key in agents):
                    return {}
                agents[key] = digest(agent)
            return agents
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, RecursionError):
        # A missing, locked or incompatible projection supplies no confirmation.
        return {}
