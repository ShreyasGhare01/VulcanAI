# Web Search Skill

Searches the web: say `search the web for <words>` (or `search google for <words>`).

- It declares `web.open`, a consequential permission: it is off until enabled in the HUD toolbox,
  and even then every search waits for you to approve it. The pop-up shows the exact words.
- **With SearXNG** (a free search engine running on this computer, no API key): Vulcan asks it for
  the top results (`/search?format=json`), and the model answers from the titles and snippets of
  at most 4 results in that message's one call (`AskModel`), with the links listed under the
  answer. The results are labelled as untrusted outside text, and nothing from them goes into
  long-term memory. Only snippets are read, not whole pages, to keep the answer quick on a CPU.
  When the model picks this tool itself, its one call is already used, so the reply is the list
  of results.
- **Without SearXNG** (the address is empty, it isn't running, it takes over 6 s, or it finds
  nothing), the search opens in your web browser as before, and the reply says why.
- Set up SearXNG on Ubuntu with Docker: `bash scripts/searxng_setup.sh` (`stop` / `remove` to turn
  it off). It listens only on `127.0.0.1:8888`, restarts with the computer, and keeps its
  settings in `~/.vulcan/searxng/settings.yml` (which must keep `json` under `search: formats:`).
  On another system, any SearXNG with JSON turned on works:
  `docker run -d --restart unless-stopped -p 127.0.0.1:8888:8080 -v <folder>:/etc/searxng searxng/searxng`.
- The address is HUD Settings > System > **SearXNG address** (`VULCAN_WEB_SEARXNG_URL`, default
  `http://127.0.0.1:8888`; only this computer is allowed; empty turns it off; applies at once).
- Which browser opens is Settings > System > **Web browser** (applies at once;
  `VULCAN_WEB_BROWSER` / `VULCAN_WEB_BROWSER_PATH` also work). **Automatic** (the default) uses the
  computer's default browser (`xdg-open` on Linux). Or pick Chrome, Chromium, Firefox, Edge, Brave,
  Opera, Opera GX or Vivaldi: each is looked for in its usual install folders, on PATH, and on
  Linux in `/snap/bin` (Snap browsers such as Opera GX) and Flatpak's exports. **Custom** runs the
  program in "Custom browser program". A browser that isn't found falls back to the default
  browser, and the reply says so.
- The leak guard hides keys, codes and card numbers from the search words. The words still go to
  the search engines SearXNG asks (or to Google), so don't search for anything private.
