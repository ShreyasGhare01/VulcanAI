# Web Search Skill

Opens a Google search in Chrome: say `search the web for <words>`.

- It declares `web.open`, a consequential permission: it is off until enabled in the HUD toolbox,
  and even then every search waits for you to approve it. The pop-up shows the exact words.
- It only opens the page. Vulcan doesn't read the results (that would need a paid search API),
  so the answer is in your browser, not in the chat.
- Chrome is looked for in its usual install folders (and on PATH). If it isn't found, the search
  opens in your default browser instead, and the reply says so.
- The words are sent to Google as part of the address, so don't search for anything private.
