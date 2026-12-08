# codeknow plugin (Claude Code, Codex, opencode)

Gives the agent the team's shared, verified code knowledge: the `recall` / `remember` / `flag` tools,
plus hooks that inject matching notes on each prompt and ask the agent to save notes when it finishes.
Notes are shared per git repo, matched by the repo's git remote URL, whichever agent saved them.

Needs Python 3.10+ on PATH as `python`.

## Claude Code (each teammate, once)

```
/plugin marketplace add https://curious-keith-broader-prohibited.trycloudflare.com/codeknow-plugin.git
/plugin install codeknow@codeknow-team
```

Restart Claude Code. On first start the plugin installs the `codeknow` Python package from the share.

## Codex (each teammate, once)

The same plugin installs in Codex:

```
codex plugin marketplace add https://curious-keith-broader-prohibited.trycloudflare.com/codeknow-plugin.git
codex plugin add codeknow@codeknow-team
```

Restart Codex, run `/hooks` and trust the two codeknow hooks (Codex skips them until you do).

Codex does not follow an MCP server's own instructions, so on first start the plugin also adds the codeknow
rules to `~/.codex/AGENTS.md`, in a block marked `codeknow:start` / `codeknow:end`. The rest of that file is kept.
Without these rules Codex never calls `recall` or `remember` by itself.

## Team server link

The plugin uses, in order: the `CODEKNOW_SERVER` environment variable, a link you set yourself with
`python -m codeknow.cli config set server <link>`, then the link built into the plugin. Set your own link when
the built-in one is down or you run your own server; a republished plugin does not overwrite it.
When the server does not answer, the MCP log says so and `recall` returns nothing until it is back.

## opencode (each teammate, once)

```
python -m pip install --upgrade https://curious-keith-broader-prohibited.trycloudflare.com/codeknow-0.1.3-py3-none-any.whl
python -m codeknow.cli setup-opencode --server https://curious-keith-broader-prohibited.trycloudflare.com/k/yApQib5DWDaZf9Yntp4KYpor8Wyv9d5n
```

This writes `~/.config/opencode/plugins/codeknow.js` and adds the codeknow MCP server to
`~/.config/opencode/opencode.json`. Restart opencode. Undo with `python -m codeknow.cli setup-opencode --remove`.

## Maintainer

`start.bat` (one folder up) starts everything, writes the current link into `plugins/codeknow/launch.py`
and this README, commits, and publishes. To publish by hand: `git push share master`.
