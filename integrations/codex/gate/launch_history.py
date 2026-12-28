"""Ordinary Codex: match local execution evidence to outstanding calls."""

import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from .contracts import decode, digest as fingerprint
from .session import digest
from .tools import literal_shell_command, patch_paths


_ROOT_AGENT = "/root"


def _database(name):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if not home.is_absolute():
        raise ValueError("CODEX_HOME must be absolute")
    path = home / name
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("Untrusted Codex database")
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1))


def fix_result(event, tool, pending):
    """Desktop may return only text. Match the exact operation, never its stdout or diff."""
    kind = "commandExecution" if tool == "Bash" else "fileChange"
    try:
        with _database("thread_history_1.sqlite") as db:
            rows = db.execute(
                "SELECT json_extract(item_json, '$.command'), json_extract(item_json, '$.cwd'), "
                "json_extract(item_json, '$.status'), json_extract(item_json, '$.exitCode'), "
                "json_extract(item_json, '$.source'), json_array_length(item_json, '$.changes'), "
                "json_extract(item_json, '$.changes[0].path'), json_extract(item_json, '$.changes[0].kind.type'), "
                "json_extract(item_json, '$.changes[0].kind.move_path') "
                "FROM thread_items WHERE thread_id=? AND turn_id=? AND item_id=? "
                "AND item_type=? AND json_extract(item_json, '$.type')=item_type "
                "AND json_extract(item_json, '$.id')=item_id LIMIT 2",
                (event["session_id"], event["turn_id"], event["tool_use_id"], kind)).fetchall()
        if len(rows) != 1:
            return {}
        command, cwd, status, code, source, count, path, change, move = rows[0]
        args = event.get("tool_input") or {}
        if tool == "Bash":
            if (source == "unifiedExecStartup" and cwd == pending["root"]
                    and fingerprint([tool, literal_shell_command(command), cwd]) == pending["check"]
                    and type(code) is int and (status, code) in (("completed", 0), ("failed", 1))):
                return {"exit_code": code}
        elif (status, count, change, move) == ("completed", 1, "update", None):
            patch = args.get("command", args.get("patch", ""))
            if [str(p) for p in patch_paths(patch, event["cwd"])] == [path]:
                return {"status": "completed"}
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass
    return {}


def completed_workers(thread, pending):
    """Match Desktop's parent notification and the child's own terminal turn."""
    try:
        with _database("thread_history_1.sqlite") as db:
            # Narrow by indexed IDs before fetching payloads in long conversations.
            turns = {turn for _, turn in pending}
            db.create_function("awaited", 1, lambda key: digest(key.removeprefix("subagent-completed-")) in turns)
            rows = db.execute(
                "SELECT turn_id, item_id, item_json FROM thread_items WHERE item_type='subAgentActivity' AND rowid IN "
                "(SELECT rowid FROM thread_items WHERE thread_id=? AND item_id GLOB 'subagent-completed-?*' "
                "AND awaited(item_id))", (thread,))
            completed = []
            for parent, key, raw in rows:
                turn = key.removeprefix("subagent-completed-")
                item = decode(raw)
                agent = item.get("agentThreadId")
                if (item.get("type") != "subAgentActivity" or item.get("id") != key
                        or item.get("kind") != "completed" or agent == thread
                        or not isinstance(agent, str) or not agent.strip()
                        or (digest(agent), digest(turn)) not in pending):
                    continue
                evidence = db.execute(
                    "SELECT status, completed_at FROM thread_turns "
                    "WHERE thread_id=? AND turn_id=? AND root_turn_id=? AND NOT EXISTS ("
                    "SELECT 1 FROM thread_turns WHERE thread_id=? AND (typeof(completed_at)!='integer' "
                    "OR status IS NULL OR status NOT IN ('completed','interrupted','failed'))) LIMIT 2",
                    (agent, turn, parent, agent)).fetchall()
                if len(evidence) == 1 and evidence[0][0] == "completed" and type(evidence[0][1]) is int:
                    completed.append((agent, turn))
            return completed
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, RecursionError):
        return []


def indexed_resumes(finished):
    """Only activity by an already identified worker can reopen its review."""
    try:
        with _database("thread_history_1.sqlite") as db:
            rows = db.execute("SELECT thread_id, turn_id FROM thread_turns WHERE status='inProgress'")
            return [(digest(agent), digest(turn)) for agent, turn in rows
                    if isinstance(agent, str) and digest(agent) in finished and isinstance(turn, str) and turn]
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def interrupted_reviews(thread, pending):
    """Only a terminal interruption in a finished parent request can free an old role."""
    try:
        with _database("thread_history_1.sqlite") as db:
            rows = db.execute(
                "SELECT p.turn_id, c.thread_id, c.turn_id FROM thread_turns p "
                "JOIN thread_turns c ON c.root_turn_id=p.turn_id "
                "WHERE p.thread_id=? AND p.status IN ('completed','interrupted') "
                "AND typeof(p.completed_at)='integer' AND c.thread_id!=p.thread_id "
                "AND c.status='interrupted' AND typeof(c.completed_at)='integer' "
                "AND NOT EXISTS (SELECT 1 FROM thread_turns other WHERE other.thread_id=c.thread_id "
                "AND other.turn_id!=c.turn_id)", (thread,))
            return pending.keys() & {(digest(parent), digest(agent), digest(turn)) for parent, agent, turn in rows}
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return set()


def completed_parent_turns(thread):
    try:
        with _database("thread_history_1.sqlite") as db:
            return [turn for turn, in db.execute(
                "SELECT turn_id FROM thread_turns WHERE thread_id=? AND status='completed' "
                "AND typeof(completed_at)='integer'", (thread,)) if isinstance(turn, str) and turn]
    except (OSError, sqlite3.Error, ValueError):
        return []


def command_exits(agent, turn, pending):
    """A command's exit is evidence of completion only, never a successful check."""
    try:
        with _database("thread_history_1.sqlite") as db:
            db.create_function("awaited", 1, lambda call: digest(call) in pending)
            rows = db.execute(
                "SELECT item_id, item_type, item_json FROM thread_items "
                "WHERE thread_id=? AND turn_id=? AND awaited(item_id)", (agent, turn))
            seen, exits = set(), set()
            for call, kind, raw in rows:
                key = digest(call)
                if key in seen:
                    exits.discard(key)
                    continue
                seen.add(key)
                if kind != "commandExecution":
                    continue
                item = decode(raw)
                code = item.get("exitCode")
                if (item.get("type") == kind and item.get("id") == call
                        and item.get("source") == "unifiedExecStartup" and type(code) is int
                        and item.get("status") == ("completed" if code == 0 else "failed")):
                    exits.add(key)
            return exits
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, RecursionError):
        return set()


def task_name_used(thread, name):
    """Refuse a known root path before reserving a role. History never authorizes a launch."""
    if not isinstance(name, str) or not name:
        return False
    try:
        with _database("thread_history_1.sqlite") as db:
            return db.execute(
                "SELECT 1 FROM thread_items WHERE thread_id=? AND item_type='subAgentActivity' "
                "AND json_extract(item_json, '$.type')=item_type AND json_extract(item_json, '$.id')=item_id "
                "AND json_extract(item_json, '$.kind')='started' AND json_extract(item_json, '$.agentPath')=? "
                "LIMIT 1", (thread, f"{_ROOT_AGENT}/{name}")).fetchone() is not None
    except (OSError, sqlite3.Error, ValueError):
        return False


def started_agents(thread, pending):
    """Fetch payloads only for the exact parent turns and calls still awaiting an ID."""
    try:
        with _database("thread_history_1.sqlite") as db:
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


def spawn_refused(message):
    """Recognize refusals before creation. Timeouts and unknown dispatch errors are inconclusive."""
    return isinstance(message, str) and (
        message == "collab spawn failed: agent thread limit reached"
        or re.fullmatch(rf"agent path `{_ROOT_AGENT}/[\w-]+` already exists", message) is not None
    )


# Desktop may omit PostToolUse when dispatch itself rejects the call.
_DISPATCH = re.compile(
    r' tool_name=collaborationspawn_agent thread\.id=(?P<thread>[\w-]+)'
    r' conversation\.id=(?P=thread) turn\.id=(?P<turn>[\w-]+) turn_id=(?P=turn)'
    r' tool_source="direct" call_id="(?P<call>[\w-]+)" codex\.tool\.phase="dispatch" aborted=false\Z'
)


def rejected_spawns(thread, pending):
    """Only a positive refusal for the original parent turn and call can release a reservation."""
    try:
        with _database("logs_2.sqlite") as db:
            rows = db.execute(
                "SELECT feedback_log_body FROM logs WHERE thread_id=? AND level='ERROR' "
                "AND target='codex_core::tools::router' AND feedback_log_body LIKE '%tool_name=collaborationspawn_agent %'",
                (thread,))
            rejected = set()
            for body, in rows:
                dispatch, _, message = body.partition("}:dispatch_tool_call_with_state: error=")
                match = _DISPATCH.search(dispatch)
                if match and match["thread"] == thread and spawn_refused(message):
                    rejected.add((digest(match["turn"]), digest(match["call"])))
            return rejected.intersection(pending)
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError):
        return set()
