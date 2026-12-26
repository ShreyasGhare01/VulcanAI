# Claude Skill

Asks Claude a question: say `ask claude: <question>`, or `ask claude about this chat: <question>` to
include the recent chat, memories and vault notes (what the HUD's Claude button adds).

- It declares `claude.ask`, a consequential permission: off until enabled in the HUD toolbox, and
  every question waits for Approve on a pop-up that shows the text, secrets already hidden.
- It needs [Claude Code](https://code.claude.com/docs/en/setup) on this computer, signed in with
  your own Claude plan. Questions use that plan's limits; there is no API bill.
- Setup and limits: MANUAL.md, "Asking Claude". Why it works this way: ADR-0021 and `skill.py`.
