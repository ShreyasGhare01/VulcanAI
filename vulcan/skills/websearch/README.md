# Web Search Skill

Opens a Google search in your web browser: say `search the web for <words>`.

- It declares `web.open`, a consequential permission: it is off until enabled in the HUD toolbox,
  and even then every search waits for you to approve it. The pop-up shows the exact words.
- It only opens the page. Vulcan doesn't read the results (that would need a paid search API),
  so the answer is in your browser, not in the chat.
- Which browser opens is set in the HUD: Settings > System > **Web browser** (applies at once;
  `VULCAN_WEB_BROWSER` / `VULCAN_WEB_BROWSER_PATH` also work). **Automatic** (the default) uses the
  computer's default browser (`xdg-open` on Linux). Or pick Chrome, Chromium, Firefox, Edge, Brave,
  Opera, Opera GX or Vivaldi: each is looked for in its usual install folders, on PATH, and on
  Linux in `/snap/bin` (Snap browsers such as Opera GX) and Flatpak's exports. **Custom** runs the
  program in "Custom browser program". A browser that isn't found falls back to the default
  browser, and the reply says so.
- The words are sent to Google as part of the address, so don't search for anything private.
