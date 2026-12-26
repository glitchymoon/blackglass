# Handoff: the AI and web side (Dev B)

You own what the AI tool and the employee interact with: the MCP connector, the local model, login
and the pages. Dev A owns Fly.io, Box and the masking core. You can build and test all of your
parts without Dev A's code, a Fly.io account or a Box account.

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
| Types you build against | `interfaces.py` in `broker/src/broker/` and `vault/src/vault/`, and `contracts/` |
| Stand-ins for the other side | `tests/fakes/` |
| Demo contract and expected results | `demo/` |
| Security and code rules | `CLAUDE.md`, `.claude/rules/` |
| Commands, hooks, worktrees | `CONTRIBUTING.md` |

## Set up

```sh
brew install uv just lefthook gitleaks gh
git clone git@github.com:glitchymoon/blackglass.git
cd blackglass
just setup
just check
```

Keep keys in `.env`. Never commit them or paste them into a chat.

## Who builds what

Each part is one branch and one pull request, and stays inside the files listed for it in
`docs/contract.md`.

| Dev A: Fly.io, Box and masking | Dev B: AI and web |
| --- | --- |
| F Fly.io checks | 5 MCP connector |
| 1 Mask and restore | 8 Clue check with the local model |
| 2 Vault API and approval gate | 4 Login and tickets |
| 6 Create and destroy vaults | 3 Review and answer pages |
| 7 Box fetch | 10 Receipt page |
| 9 Isolation button | |

```text
        DEV A                            DEV B

NOW     F   Fly.io checks                5   MCP connector
        1   mask + restore               4   login + tickets
        2   vault API + gate             3   review + answer pages
             |                                |
             +----> automatic joint test <----+
             |      (nobody waits for it)     |
             |                                |
NEXT    6   create + destroy             8   clue check (Qwen)
        7   Box fetch                    10  receipt page
        9   isolation button                  |
             |                                |
             +---------------+----------------+
                             |
               full flow on Fly.io, together
```

Start your NEXT parts as soon as your own NOW parts are done. Part 10 needs part 4. Part 6, and
running part 9 for real, wait for the Fly.io checks.

## Your parts

### 5. MCP connector (suggested model: Sonnet 5.6)

`request_document`, `get_approved_context` and `submit_answer`, plus the session store and the
client that calls the vault.

- **Done when:** Claude Code completes the flow against the stand-in vault, one employee cannot use
  another's session, and no tool returns original text, restored text, a ticket or a vault token.
- Write small stand-ins for `DocumentSource` and `VaultManager` in your tests. Dev A replaces them
  with parts 6 and 7.

### 4. Login and tickets (Opus 5.6)

The list of employees, one simple login, the page that posts a ticket to the vault, and the vault's
ticket check.

- **Done when:** expired, reused, forged and wrong-person tickets all fail, and someone without the
  employee's login cannot get a ticket.

### 3. Review and answer pages (Sonnet 5.6)

HTML only: the review page, the side-by-side answer page, and the waiting and final pages. Part 2
has the routes and the state.

- **Done when:** every type in `PageRenderer` renders, and hostile text in the document, task or
  answer shows as plain text and never runs.

### 8. Clue check (Sonnet 5.6)

Asks Qwen3.5 4B, through llama.cpp on loopback, which phrases could identify a client. Fixed phrase
rules take over if the model fails or is slow.

- **Done when:** it flags "the only children's hospital in Leeds" in `demo/masked.txt`, a slow or
  broken model still gives a result within 45 seconds, and it never raises.
- Develop on your own machine. Dev A measures the speed on Fly.io, which may mean moving to the 2B
  model, so keep the model a setting.

### 10. Receipt page (Sonnet 5.6)

Saves receipts in SQLite and shows one to the employee it belongs to.

- **Done when:** a receipt survives a restart, and anyone else gets a `404`.

## Starting an agent on a part

Run `just wt part-5`, then `just setup` in the new worktree, and paste this with the part changed:

```text
Build part 5 from docs/handoff.md. Read CLAUDE.md and docs/contract.md first.
Change only the files listed for part 5 in docs/contract.md, and its own tests.
Build against interfaces.py and the fakes in tests/fakes/. Do not change contracts/,
interfaces.py, app.py or the lockfile; if you need to, stop and tell me why.
Include tests for every "Done when" line. Run just check, then open a pull request.
```

## Working with Dev A

- **Reviews:** have a different model from the one that wrote it review each pull request, then ask
  the other developer to approve it.
- **Shared files:** `contracts/` and `interfaces.py` change only if you both agree.
- **`app.py`:** whoever merges a part connects it there.
- **`main` is protected:** pull requests only, with passing checks.
- **Together at the end:** run the full flow on Fly.io three times in a row.
