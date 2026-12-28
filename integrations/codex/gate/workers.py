"""Worker launches, client confirmations and observed turns can arrive in any order."""

from bisect import bisect_left
from dataclasses import dataclass, field


@dataclass
class Launch:
    role: str
    owner: str
    call: str
    released: bool = False
    agent: str = ""
    receipt: str = "PENDING"
    reply_key: str = ""
    refusal_delivery: list[str] = field(default_factory=list)
    # Number of refusals already seen for these arguments when this launch was admitted.
    refusal_limit: int = 0
    parent: str = ""
    run: str = ""
    client: str = ""
    root: str = ""
    expected: str = ""
    origin: str = ""
    closing: dict[str, str] = field(default_factory=dict)
    closures: dict[str, list[str] | None] = field(default_factory=dict)

    @property
    def rejected(self):
        return self.receipt in ("CONFLICT", "FAILED")

    @property
    def awaiting_receipt(self):
        # An inferred refusal has no call ID. A later identity takes precedence.
        return self.receipt == "PENDING" or (not self.call and not self.run and self.receipt == "FAILED")

    def new_refusal_delivery(self, delivery):
        return bool(delivery and self.reply_key and self.receipt == "FAILED" and delivery not in self.refusal_delivery)

    def reject(self):
        self.receipt = "CONFLICT" if self.agent or self.expected else "FAILED"

    def phase(self, worker):
        if self.rejected:
            return self.receipt
        if self.call and (self.receipt == "PENDING" or not self.run and not self.agent):
            return "PENDING"
        if self.client and (not self.expected or self.agent and self.expected != self.agent):
            return "UNCONFIRMED"
        if worker and worker.closed and not worker.running:
            return "CLOSED"
        if not worker or not worker.started:
            return "ARMED"
        return "RUNNING" if worker.running else "FINISHED"


@dataclass
class Worker:
    role: str
    launch_limit: int
    turns: dict[str, str] = field(default_factory=dict)
    closed: bool = False

    @property
    def started(self):
        return any(state in ("active", "finished") for state in self.turns.values())

    @property
    def awaiting_start(self):
        # Until the first start, an outstanding launch blocks review on its own.
        # A stray tool receipt alone does not establish a worker.
        return (self.started or self.closed) and any(
            state in ("observed", "observed_stop", "resumed") for state in self.turns.values()
        )

    @property
    def running(self):
        return "active" in self.turns.values() or self.awaiting_start

    def observe_tool(self, role, agent, turn, launch):
        """A tool can reveal a resume, but cannot authorize writes before the start."""
        if self.role != role or not turn:
            return False
        state = self.turns.get(turn)
        if state not in (None, "early"):
            return False
        # Freeze the decision now. A later turn cannot prove this was a resume.
        if launch and launch.agent == agent and self.can_resume(launch):
            self.turns[turn] = "finished" if state == "early" else "resumed"
            return True
        self.turns[turn] = "observed_stop" if state == "early" else "observed"
        return self.awaiting_start

    def can_resume(self, launch):
        return (launch.role == self.role and launch.receipt == "ACCEPTED"
                and not launch.run and not launch.client and not self.closed
                and "finished" in self.turns.values()
                and (not launch.origin or self.turns.get(launch.origin) == "finished"))

    def close(self, turns, launch):
        self.closed = True
        closed = set(turns)
        if launch.origin:
            closed.add(launch.origin)
        elif launch.client and not turns and len(self.turns) == 1:
            # The managed client rejects worker resumes. Its single turn
            # may arrive between the close and the launch confirmation.
            closed.update(self.turns)
        self.turns.update(dict.fromkeys(closed, "finished"))

    def observe(self, turn, start, launch):
        state = self.turns.get(turn)
        if start:
            ended = state in ("early", "observed_stop", "finished") or (
                self.closed and not self.turns and launch and launch.client)
            self.turns[turn] = "finished" if ended else "active"
        elif state in ("observed", "observed_stop"):
            self.turns[turn] = "observed_stop"
        elif turn:
            self.turns[turn] = "finished" if state in ("active", "finished", "resumed") else "early"


@dataclass
class Workers:
    launches: list[Launch] = field(default_factory=list)
    agents: dict[str, Worker] = field(default_factory=dict)
    refusals: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, data):
        state = cls(**data)
        state.launches = [Launch(**item) for item in data["launches"]]
        state.agents = {agent: Worker(**item) for agent, item in data["agents"].items()}
        return state

    def _bindings(self):
        """Keep exact evidence. Recompute anonymous matches instead of persisting a guess.

        A worker can cover reservations of its role made before we saw it. The
        newest reservation has the fewest eligible starts, so cover it first.
        """
        bound = {item.agent or item.expected for item in self.launches}
        free = {name: worker for name, worker in self.agents.items() if name not in bound and worker.started}
        for index in reversed(range(len(self.launches))):
            item = self.launches[index]
            agent = item.agent or item.expected
            if not (agent or item.call or item.run or item.rejected):
                agent = next((name for name, w in free.items() if w.role == item.role and w.launch_limit > index), "")
                free.pop(agent, None)
            yield index, item, agent

    @property
    def missing(self):
        for _, launch, agent in self._bindings():
            phase = launch.phase(self.agents.get(agent))
            if phase == "CONFLICT":
                return "однозначной привязки запуска исполнителя"
            if phase == "PENDING":
                return "PostToolUse запуска исполнителя"
            if phase == "ARMED":
                return "SubagentStart исполнителя"
            if phase == "UNCONFIRMED":
                return "подтверждения запуска исполнителя"
        if any(worker.awaiting_start for worker in self.agents.values()):
            return "SubagentStart исполнителя"
        if any(worker.running for worker in self.agents.values()):
            return "SubagentStop исполнителя"
        return ""

    def reserve(self, role, owner, call, parent, gate, reply_key):
        # A reply without a call ID can arrive before any anonymous retry.
        limit = 0 if gate else len(self.refusals.setdefault(reply_key or owner, []))
        self.launches.append(Launch(role, owner, call, parent=parent, reply_key=reply_key,
                                    refusal_limit=limit, run=gate.run if gate else "",
                                    client=gate.client if gate else "", root=gate.root if gate and gate.client else ""))

    def reset(self):
        # Release the ID for the next request, but retain the original turn
        # and call so late evidence can still correct a past refusal.
        for _, launch, agent in self._bindings():
            if launch.phase(self.agents.get(agent)) in ("FAILED", "CLOSED", "FINISHED"):
                launch.released = True
        return [item.call for item in self.launches if item.call and not item.released]

    def by_call(self, call, *, parent=""):
        """Only an exact parent turn may address a released call."""
        return next((item for item in self.launches if call and item.call == call
                     and (item.parent == parent if parent else not item.released)), None)

    def closed_before_start(self, call, agent):
        launch = self.by_call(call)
        worker = self.agents.get(agent)
        return bool(launch and launch.client and launch.expected == agent and worker and not worker.turns
                    and launch.phase(worker) == "CLOSED")

    def assignment(self, agent):
        return next((item for _, item, name in self._bindings() if agent == name), None)

    def ordinary_turns(self):
        """Only an identified ordinary worker can finish from Desktop history."""
        for launch in self.launches:
            if launch.run or launch.client or launch.receipt != "ACCEPTED" or not launch.agent:
                continue
            worker = self.agents[launch.agent]
            for turn, state in worker.turns.items():
                if turn and state in ("active", "resumed", "finished"):
                    yield launch.agent, turn, worker.role, state

    def indexed_resume(self, agent, turn):
        """A live Desktop turn supersedes even a finished record for the same ID."""
        worker = self.agents[agent]
        if worker.turns.get(turn) != "active":
            # The index blocks review but cannot authorize a worker's tools.
            worker.turns[turn] = "resumed"

    def record_identity(self, agent, role):
        """Freeze eligible launches on first evidence, even a tool call or a stop before start."""
        return self.agents.setdefault(agent, Worker(role, len(self.launches)))

    def _launch_limit(self, agent):
        worker = self.agents.get(agent)
        return worker.launch_limit if worker else len(self.launches)

    def unbound_launches(self, agent):
        """A tentative anonymous match can move when launch receipts arrive."""
        worker = self.agents.get(agent)
        return [item for item in self.launches[:self._launch_limit(agent)]
                if not (item.rejected or item.agent or item.expected) and (not worker or item.role == worker.role)]

    def candidate(self, role, agent):
        # A pending ordinary launch keeps its protocol across an interrupt.
        # Only serialized project starts can establish a binding in observe().
        limit = self._launch_limit(agent)
        available = None
        for index, item, bound in self._bindings():
            if bound == agent:
                return item
            if index < limit and not item.rejected and item.role == role and not bound:
                available = item
        return available

    def _bound_worker(self, agent, role, client, run=None):
        item = self.assignment(agent)
        if (item and not item.rejected and item.role == role and item.agent == agent and (run is None or item.run == run)
                and client == item.client and (not item.client or item.expected == agent)):
            return self.agents.get(agent)

    def authorized(self, agent, role, turn, client, *, run=None):
        worker = self._bound_worker(agent, role, client, run)
        return worker and not worker.closed and worker.turns.get(turn) == "active"

    def accepts_stop(self, agent, role, turn, client):
        """A cancelled turn may still owe the client an acknowledgement."""
        worker = self._bound_worker(agent, role, client)
        if not worker:
            return False
        state = worker.turns.get(turn)
        return state == "active" or (worker.closed and state == "finished")

    def awaiting_start(self):
        # A late ordinary start must not be mistaken for the new project's worker.
        return any(not item.rejected and not (item.agent if item.run else bound)
                   for _, item, bound in self._bindings())

    def _can_bind(self, launch, agent, *, unexpected=False):
        """Both client and tool evidence must name one eligible launch for this worker."""
        worker = self.agents.get(agent)
        if (worker and worker.role != launch.role or launch.agent not in ("", agent)
                or launch.expected not in ("", agent)):
            return False
        for index, item in enumerate(self.launches):
            if item is launch:
                # A receipt without PreToolUse records an existing worker, not a new authorization.
                if not unexpected and index >= self._launch_limit(agent):
                    return False
            elif agent in (item.agent, item.expected):
                return False
        return True

    def confirm(self, launch, client, parent, agent):
        if launch.rejected or client != launch.client or parent != launch.parent or not self._can_bind(launch, agent):
            return False
        self.record_identity(agent, launch.role)
        launch.expected = agent
        if not launch.run:
            launch.agent = agent
        return True

    def _settle_refusals(self, key):
        """Recompute anonymous failures from the available evidence, including late IDs.

        A call with an ID can account for an unbound reply. Reserve its
        earliest possible delivery so later requests keep their options.
        Then match anonymous launches newest first, just as for starts.
        """
        receipts = self.refusals.get(key)
        if not receipts:
            return False
        named = [item for item in self.launches if item.reply_key == key and item.receipt in ("PENDING", "FAILED")]
        free = self._unbound_refusals(named, receipts)
        for item in named:
            if not item.refusal_delivery:
                first = bisect_left(free, item.refusal_limit)
                if first < len(free):
                    free.pop(first)
        # A remaining reply without IDs may be a copy of the first free
        # delivery. Treat them as one, retaining the earlier admission bound.
        if len(free) > 1 and not receipts[free[0]]:
            free.pop(1)
        reopened = False
        for item in reversed(self.launches):
            if item.owner != key or item.call or item.run or not item.awaiting_receipt:
                continue
            if free and item.refusal_limit <= free[-1]:
                free.pop()
                item.reject()
            else:
                reopened |= item.rejected
                item.receipt = "PENDING"
        return reopened

    @staticmethod
    def _unbound_refusals(named, receipts):
        known = {delivery for item in named for delivery in item.refusal_delivery}
        free = [i for i, delivery in enumerate(receipts) if delivery and delivery not in known]
        # An initial reply without either ID can stand alone or cover a
        # confirmed refusal missing its delivery ID. Only calls already
        # admitted at that point can later identify it as a replay.
        if not receipts[0]:
            initial = [item for item in named if item.refusal_limit == 0]
            if not any(item.refusal_delivery for item in initial):
                free.insert(0, 0)
        return free

    def reject(self, launch, delivery=""):
        launch.reject()
        if delivery and launch.reply_key:
            launch.refusal_delivery.append(delivery)
        return self._settle_refusals(launch.reply_key) or launch.receipt == "CONFLICT"

    def tracks_replies(self, key):
        return key in self.refusals

    def unbound_refusal(self, owner, delivery):
        receipts = self.refusals[owner]
        if not receipts or delivery and delivery not in receipts:
            receipts.append(delivery)
        return self._settle_refusals(owner)

    def response(self, launch, role, owner, call, agent, origin, failed, delivery):
        """Return whether the receipt reveals new or contradictory work."""
        if launch and not launch.awaiting_receipt:
            if failed and launch.new_refusal_delivery(delivery):
                return self.reject(launch, delivery)
            return False
        unexpected = launch is None
        if unexpected:
            if failed:
                return False
            # A missed PreToolUse still leaves a potential writer.
            launch = Launch(role, owner, call)
            self.launches.append(launch)
        if failed:
            return self.reject(launch, delivery)
        if agent:
            if not self._can_bind(launch, agent, unexpected=unexpected):
                launch.receipt = "CONFLICT"
                return True
            worker = self.record_identity(agent, launch.role)
            launch.agent = agent
            launch.origin = origin
            # A tentative match may have closed this worker before its launch
            # identified the first turn. Apply only that new evidence.
            if worker.closed and origin:
                worker.close((), launch)
        # A receipt with neither a call nor an agent cannot bind anyone.
        if call or agent:
            launch.receipt = "ACCEPTED"
            if self._settle_refusals(launch.reply_key or launch.owner):
                return True
        return unexpected or bool(agent and not self.agents[agent].started)

    def reservation(self, owner, call, agent, parent):
        if call:
            return self.by_call(call, parent=parent) or self.by_call(call)
        # Prefer the newest compatible request. Earlier starts may have
        # only one eligible slot. An exact repeat always keeps its own slot.
        limit = self._launch_limit(agent)
        pending = None
        for index, item in enumerate(self.launches):
            if item.call or item.owner != owner:
                continue
            if agent and item.agent == agent:
                return item
            if item.awaiting_receipt and index < limit:
                pending = item
        return pending

    def ignores(self, role, agent, turn, start):
        worker = self.agents.get(agent)
        if not worker:
            return False
        state = worker.turns.get(turn)
        if start:
            return worker.role != role or state in ("finished", "active")
        return worker.role != role or state == "finished" and not worker.closed

    def observe(self, role, agent, turn, start):
        worker = self.record_identity(agent, role)
        if worker.role != role:
            return False
        launch = None
        if start and not worker.started:
            launch = self.candidate(role, agent)
            if launch and launch.run and launch.role == role:
                launch.agent = agent
        worker.observe(turn, start, launch)
        launch = self.assignment(agent)
        return bool(launch and launch.role == role)

    def resolve_closures(self):
        for _, launch, agent in self._bindings():
            if agent not in launch.closures:
                continue
            worker = self.agents.get(agent)
            phase = launch.phase(worker)
            if phase in ("ARMED", "RUNNING", "FINISHED", "CLOSED"):
                if launch.run:
                    launch.agent = agent
                worker = self.record_identity(agent, launch.role)
                worker.close(launch.closures[agent] or (), launch)
                # A later receipt can bind this anonymous launch to a different agent.
                del launch.closures[agent]
