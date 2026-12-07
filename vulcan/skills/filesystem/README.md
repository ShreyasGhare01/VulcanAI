# Filesystem Skill

Reads text files inside Vulcan's workspace folder (`VULCAN_APP_WORKSPACE_DIR`, default
`./vulcan/workspace`). Paths that lead outside it (absolute paths, `..`, symlinks) are refused.
Declares `filesystem.read` only; writing is the separate `filewriter` skill. Disabled until enabled in the HUD toolbox.
