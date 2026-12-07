# Git Skill

Read-only views of git repositories you list in `VULCAN_GIT_REPOS` (folder paths separated by
`;` on Windows, `:` elsewhere). Nothing else on disk can be looked at.

- `git status [repo]`: `git status --short --branch`
- `git log [repo]`: the last 15 commits, one line each
- `git branches [repo]`: `git branch -vv`

`[repo]` is the repository's folder name; leave it out if you listed only one. Commands are
fixed (you can't pass other git arguments), run without a shell, with prompts, pagers and the
fsmonitor hook turned off, and are stopped after 15 seconds. It declares `git.read`, a read-only
permission: once enabled in the HUD toolbox it runs without asking.
