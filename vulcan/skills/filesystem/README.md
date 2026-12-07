# Filesystem Skill

Reads text files inside Vulcan's workspace folder (`VULCAN_APP_WORKSPACE_DIR`, default
`./vulcan/workspace`). Paths that lead outside it (absolute paths, `..`, symlinks) are refused.
Declares `filesystem.read` only; it can't write. Disabled until enabled in the HUD toolbox.
