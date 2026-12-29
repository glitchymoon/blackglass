# Blackglass

**Review what an MCP-compatible AI tool receives from a confidential file.**

Blackglass opens each document in its own sealed [Fly.io Sprite](https://fly.io/sprites), with
internet access blocked by the host. The vault masks detected sensitive values and flags clues that
could identify someone. The employee can edit the masked text, for example to make a flagged detail
more general. The AI tool receives exactly what the employee approves. The vault restores names and
other eligible values in the employee’s answer and is deleted when the review ends.

> Built for the Fly.io Hack-mas hackathon.
> [Try the live demo](https://bg-broker-canxm.sprites.app) ·
> [Watch the recording](https://drive.google.com/file/d/1iFUUkj8rdERBcHPLPMd2xODjODb__h0Y/view?usp=drive_link) ·
> [Read the announcement on X](https://x.com/okgopika/status/2137829549953929284).
> Use made-up files in the live demo. The recording shows the full Box and Claude Code workflow
> on Fly.io and is available if the live demo reaches its spending limit.

| Built with | Used for |
| --- | --- |
| **Fly.io Sprites 2** | A sealed, single-use microVM for every document |
| Sprite checkpoints and forks | A new vault copied from a sealed template in about a second |
| Egress policies | `deny *` on every vault, enforced by the host, not by our code |
| Service grants | Browsers can reach a vault, but a vault can reach nothing |
| **Box connector** | The broker reads files from one Box folder, holding no Box key |
| MCP | Claude Code, Cursor or any MCP client asks for documents through the broker |
| Qwen3.5 4B on llama.cpp | A local model inside the vault that flags telling details |
| GLiNER small | A local model inside the vault that finds names on no list |

## The problem

Employees paste contracts, customer records and financials into AI tools every day, because the
tools are useful. Companies either ban the tools, and get shadow AI, or accept that confidential
data goes to a third party. Redaction tools exist, but they run on the same machine as everything
else, the employee cannot check what is sent, and the answer comes back full of placeholders.

## How it works

```mermaid
sequenceDiagram
    autonumber
    actor E as Employee
    participant AI as AI tool (Claude Code)
    participant B as Broker Sprite
    participant BX as Box (via Sprites connector)
    participant V as Vault Sprite (sealed, one per document)

    E->>AI: "List the risks in the Acme contract"
    AI->>B: MCP request_document(description, task)
    B->>BX: find and fetch the file (connector holds the key)
    B->>V: fork the sealed template, send the document
    Note over V: hide values with rules + local models<br/>flag clues with Qwen3.5 4B, all offline
    B-->>AI: session ID and approval link (no text)
    E->>V: open the link, read and edit the exact text, approve
    AI->>B: get_approved_context → the approved text, including edits
    AI->>B: submit_answer(answer about [COMPANY_1], [AMOUNT_1]…)
    B->>V: answer
    Note over V: put the real names back
    E->>V: read the finished answer, Finish
    B->>V: destroy the vault, keep a receipt
```

1. **Fetch.** The AI tool asks the broker for a document by description. The broker finds the one
   clear match in the Box folder through the Sprites Box connector, so it never holds a Box key.
2. **Hide.** The broker forks a new vault from a sealed template and passes it the file. Inside the
   vault, fixed rules, the company's list of names and a local name model replace the names,
   amounts, contacts and passwords they detect with placeholders such as `[COMPANY_1]` or
   `[AMOUNT_2]`. A local Qwen model flags clues that identify a client without naming it, like "the
   only children's hospital in Leeds". Detection can miss a value, which is why the next step exists.
3. **Approve.** The employee opens the vault's review page in their own browser, logged in with a
   one-time ticket. They can review the flagged clues and edit the text before approving or rejecting
   it. Clues are advisory. An output guard refuses an edit that would reveal a detected hidden value.
   The AI receives exactly the text the employee approves, including their edits and any sensitive
   content still visible at approval.
4. **Restore.** The AI answers about placeholders. The vault puts the real values back, and only
   the employee sees the result. Passwords stay hidden even there.
5. **Destroy.** Finishing, rejecting or a 35 minute timeout deletes the vault. The broker keeps a
   receipt of what was hidden and approved, never the text.

## Why the document stays private

- **Isolation by the platform, not by promises.** Each vault is a separate Firecracker microVM
  with a `deny *` egress policy. Copies of the template inherit the policy at fork time, and the
  vault cannot remove it. We checked this on Fly.io: no request and no DNS query got out.
- **The broker forwards Box files as bytes.** Masking, review and restoration happen inside the vault.
- **The AI tool receives the approved text.** It includes ordinary document text and placeholders
  for detected sensitive values. The original document and restored answer are available in the
  employee’s vault session.
- **Detection runs offline.** Both detection models run inside the sealed vault.
- **Narrow credentials.** The broker's Sprites token can only fork the template and manage Sprites
  named `bg-v-*`. The Box connector admits only the broker. Every vault gets its own random token.
- **Built-in proof.** The review page has a "Test isolation" button: the vault tries to reach the
  internet while the employee watches, and reports that it was blocked.

## Verified on Fly.io

Every claim the design depends on was tested against real Sprites on 2026-12-27
([details](docs/fly-checks.md)):

| Check | Result |
| --- | --- |
| Sealed | PASS: no request and no DNS query left a vault, and it could not remove its own rules |
| Reachable | PASS: a browser opens a private vault through one service grant |
| Separate | PASS: a vault cannot reach other Sprites, use a connector or create a Sprite |
| Lifecycle | PASS: fork 1.4 s, token 3.0 s, start 1.9 s, destroy 6.9 s, all with the broker's narrow token |
| Sleep | PASS: an idle vault suspends and wakes with its state |
| Speed | PASS: Qwen3.5 4B reads a page in 16 s on a sealed copy, after 25 s to load |

## Try it

### On your computer

Needs [uv](https://docs.astral.sh/uv/), [just](https://just.systems),
[Lefthook](https://lefthook.dev) and [Gitleaks](https://gitleaks.io). Runs on macOS and Linux
(on Windows, use WSL).

```sh
just setup        # Python 3.12, dependencies, git hooks
just name-model   # optional, once: the local name model (about 370 MB)
just demo         # the whole flow, with stand-ins for Box and Fly.io
```

`just demo` prints two ways in:

- **The demo page**, at the localhost URL printed by `just demo`. Try the made-up contract or
  upload your own text. The page uses a prepared answer and requires no login or AI tool.
- **Your own AI tool**, the real flow. For Claude Code:

  ```sh
  DEMO_URL="http://localhost:PORT" # Replace with the URL printed by just demo
  claude mcp add --transport http blackglass "$DEMO_URL/mcp" \
    --header "Authorization: Bearer <token printed by just demo>"
  ```

  Then ask: _"Use blackglass to get the Acme contract and list its risks."_ and open the link it
  gives you.

Vaults are not sealed on your computer, so use made-up files only.

### On Fly.io

```sh
export SPRITES_TOKEN="$(flyctl tokens create sprites --org ORG --name blackglass --expiry 168h)"
export BROKER_BOX_API_URL="http://sprite.internal/v1/gateway/box/CONNECTION_ID"
export BROKER_BOX_FOLDER_ID="FOLDER_ID"
uv run python scripts/deploy.py up     # template with both models, sealed; then the broker
uv run python scripts/deploy.py down   # deletes every Sprite it made
```

It fits the Free plan: the broker, the template and one vault are three Sprites. See
[docs/deploy.md](docs/deploy.md) for the Box connector and what costs money.

## Project layout

| Path | What it is |
| --- | --- |
| `broker/` | FastAPI app: MCP server, employee login, Box fetch, vault lifecycle, receipts, demo page |
| `vault/` | FastAPI app that runs in each sealed Sprite: masking, clue check, review and answer pages, restore, isolation drill |
| `contracts/` | Types shared by both, the only code they share |
| `scripts/deploy.py` | Builds the sealed template and the broker on Fly.io, and takes them down |
| `scripts/fly/` | The checks that tested the design against real Sprites |
| `demo/` | The made-up contract every test and demo uses |
| `docs/` | [Broker and vault contract](docs/contract.md), [Fly.io findings](docs/fly-checks.md), [deployment](docs/deploy.md) |
| `tests/` | About 2,300 tests: unit, contract, whole-flow and security boundaries |

## Quality

- `just check` runs exactly what CI runs: the lockfile, Ruff, Pyright in strict mode, all tests and
  a Gitleaks secret scan.
- The broker and vault share only `contracts/`. A test checks that neither imports the other.
- Hostile input is tested on purpose: HTML in documents, look-alike placeholders, Unicode tricks,
  oversized files, forged tickets and replayed requests.
- On made-up English documents, the name model hides about 98 in 100 names of people and 97 in 100
  company names (`tests/vault/names`). The rest is why the employee reviews the text.

## Limits

This is a hackathon prototype. Do not use it with real confidential data yet.

- Plain text and Markdown files only. PDF and Word are next.
- One Box folder, readable by every demo employee. Real deployments need per-employee Box rights.
- Sprites 2 runs in one region and is not yet covered by Fly.io's SOC 2 report.

## Business model

Per-seat pricing for companies that want their staff to use AI tools on real work without sending
confidential data out: about $15–25 per employee per month, with admin rules per folder ("allowed",
"vault only", "never") and receipts for compliance teams.

## License

[Apache License 2.0](LICENSE)
