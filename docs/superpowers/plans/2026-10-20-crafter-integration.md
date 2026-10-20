# Crafter integration and resumable publication

Approved v0.7 #79/#80/#82. A Crafter call runs between the Director and checkpoint
1 when requests exist. Its tools and strict schemas are identical for SDK,
Claude Code, Codex and interactive runners.

1. Register pathless library/authoring ToolSpecs; attach image budgeting and
   untrusted-data framing. Only the controller can finalize G10.
2. Add persisted invention options and the Crafter binding/prompt/config. Hash
   authored requests into a stable session shared across reels. Freeze discovery
   input before the first call, and never key it by a run timestamp.
3. Accept one outcome per request: an existing ref, a queued draft, or a reason
   to use the required fallback. Validate kind/constraints/params. Run G10 and
   publish queued drafts before recording outcomes.
4. Keep authored placeholders and request intent in plan.json; save outcomes
   separately and expand them consistently before checkpoint/rendering. Interactive
   interruptions propagate; real authoring failure resolves a fallback.
5. Director check_plan validates fallbacks, reuse justifications and plan costs.
   Add discovery tools to relevant agents, and Colorist-owned authoring tools.
6. Test tool ACLs, restarts/idempotence, fallback execution, queued G10, budgets,
   and a complete fake-agent pipeline. Regenerate agent definition files.
