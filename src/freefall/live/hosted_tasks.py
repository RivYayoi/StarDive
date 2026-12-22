"""Raixis speech can request a planner turn, never supply executable actions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class Utterance:
    text: str
    mode: str
    scope: tuple
    frame_generation: int
    job: object
    task_id: int | None
    owner: str | None


class HostedTasks:
    """One-shot authority created only by accepted ASR, scoped to one desktop."""

    def __init__(self, agent):
        self.agent = agent
        self.s = agent.s
        self.submitting: Utterance | None = None
        self.pending: Utterance | None = None
        self.ready: Utterance | None = None
        self.responding = False
        self.resume = asyncio.Event()
        self.resume.set()

    def clear(self):
        self.pending = self.ready = self.submitting = None
        self.responding = False
        self.resume.set()

    def heard(self, text):
        self.ready = None
        s = self.s
        self.pending = Utterance(
            text, s.mode, self.agent._scope(), s._frame_generation, s.job, s.current, s.voice_context.owner
        )
        if s.turn_busy():
            self.resume.clear()

    def begin(self, from_speech):
        self.ready = self.pending if from_speech else None
        self.pending = None
        self.responding = False

    def current(self, turn):
        s = self.s
        return (
            s.live is self.agent
            and not self.agent.closed
            and not s._closed
            and not s.guard_tripped()
            and not s.stopping
            and s.voice_context.owner == turn.owner
            and s.mode == turn.mode == self.agent._mode
            and self.agent._scope() == turn.scope
            and s._frame_generation == turn.frame_generation
            and s.job is turn.job
        )

    async def submit(self, op: str):
        turn, self.ready = self.ready, None
        if turn is None or op not in ("start", "supplement", "replace") or not self.current(turn):
            return {"ok": False, "error": "no_current_request"}
        s = self.s
        self.responding = True
        try:
            revision = None
            if s.turn_busy():
                if op == "start" or turn.task_id is None or turn.task_id != s.current:
                    return {"ok": False, "error": "busy"}
                if op == "supplement":
                    revision = turn.task_id
                # Stop the old planner before admitting the revision. No queued
                # coordinate or pending approval belongs to the next plan.
                await s.emit("live.activity", who="agent", active=True, cancel_actions=True)
                if not self.current(turn) or s.current != turn.task_id:
                    return {"ok": False, "error": "task_changed"}
                unconfirmed = s.sent_cmd_id in s.pending
                await s.stop(notify=unconfirmed)
                if unconfirmed:
                    return {"ok": False, "error": "unconfirmed_input"}
            elif op != "start":
                return {"ok": False, "error": "task_changed"}
            if not self.current(turn):
                return {"ok": False, "error": "task_changed"}
            s.request_pointer = None
            self.submitting = turn
            outcome = await s.start(turn.text, key=revision, voice_turn=turn)
            return {"ok": True, "state": "submitted", "task_id": outcome["task_id"]}
        finally:
            self.submitting = None
            self.resume.set()
