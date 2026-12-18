# Smart Home Skill

Lights, plugs, LED strips and fans through your own [Home Assistant](https://www.home-assistant.io),
with no model call: `lights off`, `turn on the desk plug`, `bedroom lights off`,
`set the LEDs to red`, `make the desk lamp warm white at 40%`, `dim the lights`. The phrases are
in `vulcan/cognition/instant.py`; the client is `vulcan/services/home_assistant.py`.

- **Only from those phrases.** The model is never offered these tools.
- **No pop-up.** Its permission, `home.control`, is a harmless control like the `controls`
  skill's (`INSTANT_ACTIONS` in `vulcan/core/permissions.py`). Each use is still in the Life Log.
- **Never security devices.** It only touches `light`, `switch`, `fan`, `input_boolean` and
  `media_player` entities. Asked to switch a lock, door or alarm, it says so and does nothing:
  those are the `homesecurity` skill's, which asks every time.
- **Finding devices.** By the name shown in Home Assistant ("Desk Plug"), by an area ("bedroom
  lights"), by all of a kind ("lights", "plugs"), by words in the name ("leds" -> "LED Strip"),
  or a near spelling. When one word fits several devices ("desk") it asks for the full name
  rather than guess.
- **Setup:** `docs/home_assistant_setup.md`. The address is the `home.url` setting (HUD Settings
  > System); the token is in `<workspace>/home_assistant_token` (only you can read it) or
  `VULCAN_HOME_TOKEN`, and is only ever sent to that address.
- **Untested against a real Home Assistant** when written: tested with a fake one.
