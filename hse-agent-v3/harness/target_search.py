"""State for the optional, task-local target phase of the contest search."""


STAGNATION = {"hard_stagnation", "soft_stagnation", "verification_stall", "invalid_tool_arguments"}


class TargetSearch:
    def __init__(self, config):
        self.config = config or {}
        self.enabled = self.config.get("enabled", False)
        self.focus = None
        self.general_episodes = set()
        self.target_episodes = set()
        self.first_target_reply = None
        self.visits = []
        self.switch = None

    def received(self, episode, number):
        if self.focus is None and episode > 1:
            self.general_episodes.add(episode)
        elif self.focus:
            self.target_episodes.add(episode)
            if self.first_target_reply is None:
                self.first_target_reply = number

    @property
    def available(self):
        return (self.enabled and self.switch is None and self.config["max_calls"] > 0
                and self.config["task_seconds"] > 0 and self.config["max_cases_per_task"] > 0)

    def eligible(self, trigger, grace, tracker):
        return (self.available
                and len(self.general_episodes) >= self.config["min_general_restarts"]
                and trigger and trigger["reason"] in STAGNATION and not grace
                and tracker.turns and not tracker.turns[-1]["signal_targets"])

    def next_focus(self, opened):
        # Stable dataset order breaks ties, and closed submissions never re-enter.
        return min(opened, key=self.visits.count)

    def choose(self, alias):
        self.focus = alias
        self.visits.append(alias)

    def metadata(self):
        return {"search_mode": "target" if self.focus else "general", "focused_target": self.focus}

    def report(self, reason, calls, cases, elapsed):
        if self.switch:
            status = "entered" if self.target_episodes else "reserve_without_focused_reply"
        elif not self.enabled:
            status = "disabled"
        elif not self.config["max_calls"]:
            status = "no_target_share"
        elif len(self.general_episodes) < self.config["min_general_restarts"]:
            status = "general_restart_threshold_not_reached"
        else:
            status = "no_eligible_stagnation"
        base = self.switch or {"calls": calls, "cases": cases, "seconds": elapsed}
        return {"status": status, "stop_reason": reason, "general_restarts": len(self.general_episodes),
                "transition": self.switch, "focus_history": self.visits,
                "first_target_reply": self.first_target_reply, "answered_target_episodes": len(self.target_episodes),
                "target_allowance": self.config.get("max_calls", 0) if self.enabled else 0,
                "base_calls": base["calls"], "target_calls": calls - base["calls"],
                "base_cases": base["cases"], "target_cases": cases - base["cases"],
                "base_seconds": base["seconds"], "target_seconds": max(0, elapsed - base["seconds"])}
