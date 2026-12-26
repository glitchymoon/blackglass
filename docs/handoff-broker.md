# Handoff: the broker side (Dev B)

You own everything around the vault: the AI tool's connection, login, Box, Fly.io and the vault's
lifecycle. Dev A owns the vault, which is everything that touches document text. You can build and
test your whole side without Dev A's code.

## What we are building

An employee asks their AI tool about a confidential file. The broker fetches the file and hands it
to a sealed vault. The vault hides names and secrets, and the employee approves the exact text. The
AI gets only that text and answers with placeholders. The vault puts the names back on its own page,
and the broker destroys the vault.

**The demo:** Claude Code asks for a summary of one made-up contract in Box, and the whole flow runs
on Fly.io.

## Where things are

| What | Where |
| --- | --- |
| API rules, status flow, file ownership | `docs/contract.md`. **Read this first.** |
| Types you build against | `broker/src/broker/interfaces.py` and `contracts/` |
| Stand-in vault for your tests | `tests/fakes/vault.py` |
| Demo contract and expected results | `demo/` |
| Security and code rules | `CLAUDE.md`, `.claude/rules/` |
| Commands, hooks, worktrees | `CONTRIBUTING.md` |

All but the last two rows arrive with
[pull request #1](https://github.com/glitchymoon/blackglass/pull/1). Until it is merged they may
still change, so read them there but start only part F.

## Set up

```sh
brew install uv just lefthook gitleaks gh
git clone git@github.com:glitchymoon/blackglass.git
cd blackglass
just setup
just check
```

You also need:

- **A Fly.io account, in your name.** The Free plan allows one member and three Sprites: the
  broker, the vault template and one live vault.
- **A separate Box account with made-up files only.** Put `demo/contract.txt` in it.

Keep keys in `.env` or in a Sprites connector. Never commit them or paste them into a chat.

## Your parts

Each part is one branch and one pull request, and stays inside its own files.

| Part | Files | Can start | Suggested model |
| --- | --- | --- | --- |
| F Fly.io checks | `scripts/fly/` | Now | Sonnet 5.6 |
| 4 Login and tickets | `broker/src/broker/login/`, `vault/src/vault/tickets/` | After #1 | Opus 5.6 |
| 5 MCP connector | `broker/src/broker/mcp/` | After #1 | Sonnet 5.6 |
| 6 Create and destroy vaults | `broker/src/broker/vaults/` | After F passes | GPT-6.2 Sol |
| 7 Box fetch | `broker/src/broker/box/` | After #1 | Sonnet 5.6 |
| 10 Receipt page | `broker/src/broker/receipts/` | After 4 | Sonnet 5.6 |

Parts 4, 5 and 7 can run at the same time.

```text
F Fly.io checks ------> 6 create + destroy --+
                                             |
#1 merged --+--> 4 login ---> 10 receipt ----+--> deploy, full flow on Fly.io
            +--> 5 MCP connector ------------+
            +--> 7 Box fetch ----------------+
```

### F. Fly.io checks (do this first)

A failure here changes the design, so tell Dev A the same day. Write each check as a script that
prints pass or fail, and record the results in `docs/fly-checks.md`.

1. **Sealed:** block all outgoing traffic on a template Sprite, then copy it. From the copy, web,
   raw IP and DNS requests to the outside must all fail.
2. **Reachable:** a browser can still open a page served by that copy, and post a form to it.
3. **Separate:** the vault cannot reach the broker, use the Box connector or control other Sprites.
4. **Lifecycle:** from the broker Sprite, create a copy, give it its own `VAULT_BROKER_TOKEN`,
   start it and destroy it. Note how long each step takes.
5. **Sleep:** find out what an idle Sprite does to running timers. Expiry must follow the clock,
   not time spent awake.
6. **Speed:** run Qwen3.5 4B (4-bit) with llama.cpp on a default Sprite, and time an answer to
   about one page of text. Try the 2B model if it needs more than 45 seconds.

From the Fly.io docs, not tested by us yet: adding the first network rule to a running Sprite
restarts it, so put the rules on the template. A copy keeps the disk and network rules but not
memory. Start at <https://docs.fly.io/sprites/index.md>.

### 4. Login and tickets

One simple employee login, the page that posts a ticket to the vault, and the vault's ticket check.

- **Done when:** expired, reused, forged and wrong-person tickets all fail, and someone without the
  employee's login cannot get a ticket.
- The ticket check is the one piece you write inside `vault/`. It has its own folder.

### 5. MCP connector

`request_document`, `get_approved_context` and `submit_answer`, plus the session store and the
client that calls the vault.

- **Done when:** Claude Code completes the flow against the stand-in vault, one employee cannot use
  another's session, and no tool returns original text, restored text, a ticket or a vault token.

### 6. Create and destroy vaults

Copies the template, installs the token, watches each session, and destroys the vault at the end.

- **Done when:** no vault survives a finished session, a 35-minute limit, or a broker crash and
  restart. It must never destroy a Sprite that Blackglass did not create.

### 7. Box fetch

Finds the one matching file and returns its bytes, through a Sprites connector.

- **Done when:** the demo contract arrives unchanged, an unclear request returns nothing, and the
  Box key never appears on the Sprite, in logs or in errors.

### 10. Receipt page

Saves receipts in SQLite and shows one to the employee it belongs to.

- **Done when:** a receipt survives a restart, and anyone else gets a `404`.

## Starting an agent on a part

Run `just wt part-5`, then `just setup` in the new worktree, and paste this with the part changed:

```text
Build part 5 from docs/handoff-broker.md. Read CLAUDE.md and docs/contract.md first.
Change only the files listed for part 5, and its tests in tests/broker/mcp/.
Build against interfaces.py and the fakes in tests/fakes/. Do not change contracts/,
interfaces.py, app.py or the lockfile; if you need to, stop and tell me why.
Include tests for every "Done when" line. Run just check, then open a pull request.
```

## Working with Dev A

- **Reviews:** have a different model from the one that wrote it review each pull request, then ask
  Dev A to approve it.
- **Shared files:** `contracts/` and `interfaces.py` change only if you both agree.
- **`app.py`:** whoever merges a part connects it there.
- **`main` is protected:** pull requests only, with passing checks.
- **Together at the end:** deploy, then run the full flow on Fly.io three times in a row.
