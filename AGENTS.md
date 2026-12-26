# Guide for coding agents

Read [CLAUDE.md](CLAUDE.md) before you change anything. It holds the layout, commands, security
rules and conventions, and applies to every agent, not only Claude.

Claude Code loads the rules in `.claude/rules/` by itself. Other agents must open them:

- [fastapi.md](.claude/rules/fastapi.md) before changing Python in `broker/`, `vault/` or
  `contracts/`
- [comments.md](.claude/rules/comments.md) before changing any Python
