# Home Security Skill

Locks, garage doors, blinds and gates through Home Assistant: `lock the front door`,
`unlock the back door`, `close the garage door`, `open the blinds`. Same client and setup as
the `smarthome` skill (`docs/home_assistant_setup.md`).

- **Asks every time.** Its permission, `home.secure`, is consequential: each use waits for
  Approve in the HUD and is denied after 60 s, on Deny, or when no HUD is open.
- Only `lock` and `cover` entities. Alarm panels are left out on purpose (arming and disarming
  usually takes a code; do it in Home Assistant).
- Only switch it on if you have smart locks or garage doors.
