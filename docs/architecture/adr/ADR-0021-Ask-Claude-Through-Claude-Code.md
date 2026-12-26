# ADR-0021: Ask Claude Through Claude Code on the User's Own Plan

### Status
Accepted

### Date
2026-12-26

### Authors
Shreyas Ghare & Claude

---

### Context
The local model is weak at hard questions. Until now the only way to Claude was a prompt the user
pasted into claude.ai, because Shreyas won't pay for API usage and a plan sign-in inside Vulcan was
thought to be against Anthropic's terms. Anthropic's documentation says script mode (`claude -p`),
signed in with a plan, draws from that plan's limits. What it forbids is offering Claude sign-in or
plan access to other people. That this covers a personal assistant used only by the plan's owner is
our reading, not something Anthropic states.

### Decision
A `claude` skill, off by default, runs the user's own Claude Code with `claude -p`. Shreyas approved
it on 2026-12-26 on the condition that it asks each time. The rules that keep it safe are in
`vulcan/skills/claude/skill.py`: approval of the exact text, secrets hidden, nothing that could bill
an API account, a plan sign-in checked before sending, and text only.

### Alternatives Considered
*   **The Claude API:** billed per use; ruled out by Shreyas.
*   **Copy and paste only:** kept, as the fallback and for `develop:`.
*   **An `IInferenceProvider` for Claude:** would let the router choose Claude by itself, which
    can't be squared with asking each time.
*   **`claude --bare`:** quicker to start, but it ignores the plan sign-in.

### Consequences
*   **Easier:** hard questions are answered in the chat, by voice too.
*   **Harder:** Vulcan depends on another program's flags and output, which can change.

### Tradeoffs
The answer isn't streamed, and other messages wait while Claude works.

### Future Considerations
Look again if Anthropic changes its terms for script mode, or if anyone but the plan's owner uses
Vulcan: then this skill must go or use an API key of theirs.

### References
*   https://code.claude.com/docs/en/headless
*   https://code.claude.com/docs/en/legal-and-compliance
*   `vulcan/skills/claude/`, `tests/test_ask_claude.py`
