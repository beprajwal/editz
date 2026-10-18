"""Plan 3: the agent orchestrator (`editz run`), its subagents, checkpoints and cost accounting.

Agents never touch media or the shell. Each call gets a prompt, images, and a few in-process tools that wrap
editz functions; it answers by calling `submit_result` with JSON that must pass a strict pydantic schema and
the stage's own checks. The orchestrator is a deterministic state machine over status files.
"""
