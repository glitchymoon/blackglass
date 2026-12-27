# Fly.io checks

What the design needs from Fly.io Sprites, according to the docs read on 2026-12-27, and what
`scripts/fly/` found there the same day.

## Results on Fly.io, 2026-12-27

| Check | Result |
| --- | --- |
| `sealed` | **The seal holds**: no request and no DNS query got out of a copy, and it was refused when it tried to remove its rules. The check still says FAIL, because a bare TCP connection to `1.1.1.1:443` opens: Fly's own proxy accepts it. Until change 4 below is made, the isolation drill says "not blocked" |
| `reachable` | PASS |
| `separate` | PASS. A grant works despite the deny-all rule, so none may ever have a vault as its source |
| `lifecycle` | PASS: create 1.4 s, give token 3.0 s (before the first start), start 1.9 s, destroy 6.9 s. The narrow token did every step. UNKNOWN: whether it is refused everything else |
| `sleep` | PASS: an unused copy was suspended, kept its process and woke with the right time. With a long `idle_timeout_ms` it stayed awake for the 2 minutes tested |
| `speed` | PASS: about a page took 16.4 s, after 24.5 s to load the model. The vault must load it before it takes a document |

Where the docs were wrong: a checkpoint's stream ends with a `complete` line, not the `info` line
with its ID. Inside a Sprite the commands are `sprite-env policy network delete` and
`sprite-env sprite create '{"id":"NAME"}'`.

## Sources

These are the **Sprites 2** docs. Every API request needs `Sprites-Api-Version: 2026-12-01`, or it
is answered as Sprites 1, which differs. Fly's fuller reference, `ssh docs@sprites.dev`, was not
read.

## Answers

**documented**: the docs say so. **unclear**: they do not, or only partly. **contradicted**: they
say something the design did not expect.

| Question | Answer | Mark |
| --- | --- | --- |
| Copy from a template | Checkpoint the template, then fork the checkpoint. A copy gets the checkpoint's disk, service definitions and automations, plus the source's labels, CPU, RAM and disk settings and network rules as they are at fork time. It does not get memory, running processes, service grants or public URL settings. It starts stopped. [Forking](https://docs.fly.io/sprites/concepts/checkpoints) | documented |
| Set the network rules | `POST /v1/sprites/{name}/policy/network` with `{"rules":[{"domain":"*","action":"deny"}]}`. Adding the first rules cold-restarts the Sprite. [Egress policies](https://docs.fly.io/sprites/sprites-2/egress-policies) | documented |
| Is DNS blocked? | A denied domain does not resolve, and port 53 goes through the policy proxy. The docs do not say what a query sent straight to a public resolver gets. Other ports and QUIC are blocked. [Egress policies](https://docs.fly.io/sprites/sprites-2/egress-policies) | unclear |
| Can a copy loosen its rules? | No. They are enforced on the host, and from inside `sprite-env` gets `403 network_policy_read_only`. A token with `update` can, from outside. [Egress policies](https://docs.fly.io/sprites/sprites-2/egress-policies) | documented |
| Get a token into a copy | Create can take a service definition with `process.env`, but fork has no such field. Set `process.env` in the copy's service definition with `PUT /v1/sprites/{name}/services/http`. Whether that works before the first start is unclear (`lifecycle` answers). API responses that describe the Sprite can return the value, so never log them. [Service API](https://docs.fly.io/sprites/api/2026-12-01/services/create-or-replace-a-service) | documented |
| App that starts by itself | A registered service starts again on every wake and in every fork, with `"restart": "always"`. The one named `http`, port 8080, is the Sprite's web server. A request waits up to 60 seconds for it. [Services](https://docs.fly.io/sprites/concepts/services) | documented |
| Public address and who may open it | Short `https://NAME-xxxxx.sprites.app/`, long as above. Private by default: organization admins in a browser, or a token with `proxy`. A browser needs it public. A public URL passes `Authorization` to the app unless it holds a Fly.io or Sprites token. [Services](https://docs.fly.io/sprites/concepts/services) | contradicted |
| Finding our own Sprites | `GET /v1/sprites?prefix=…` by name. Records carry labels, but the list cannot filter on them, and changing labels needs organization admin rights. [List API](https://docs.fly.io/sprites/api/2026-12-01/sprites/list-sprites) | documented |
| Create, list, delete | `POST /v1/sprites`, `GET /v1/sprites`, `DELETE /v1/sprites/{name}` at `https://api.sprites.dev`, with `Authorization: Bearer <token>`. A delete finishes in the background. [API](https://docs.fly.io/sprites/api/2026-12-01) | documented |
| The broker's token | Mint a child with a `ttl` (a year at most), a `name_prefix` and only the actions below. Which actions a fork needs is unclear (`lifecycle` answers). [Scoped tokens](https://docs.fly.io/sprites/sprites-2/scoped-tokens) | unclear |
| Can a vault reach other Sprites? | Not without a service grant. Grants match labels, so copies get whatever their template's label has. See change 1 below. [Internal network](https://docs.fly.io/sprites/sprites-2/internal-network) | documented |
| Can a vault use connectors? | Only if a connector's access policy admits it; with no policy it refuses every Sprite. Whether network rules block the gateway is unclear. [Connectors](https://docs.fly.io/sprites/concepts/connectors), [Fly network](https://docs.fly.io/sprites/sprites-2/fly-private-network) | unclear |
| Idle sleep | After 30 seconds without a request, exec session or keep-awake lease: suspended (memory kept) or warm-stopped (processes lost). `idle_timeout_ms` can be 24 hours, or `auto_idle` false. [Lifecycle](https://docs.fly.io/sprites/concepts/lifecycle) | contradicted |
| Clocks and timers after sleep | The Sprites docs do not say. Fly Machines' clocks lag briefly after a suspend. The vault compares the wall clock on every request, which is the safer way. `sleep` measures it. [Suspend](https://docs.fly.io/reference/suspend-resume) | unclear |
| Plan limits | Free: 3 Sprites, 10 creates a minute (forks count), $5 a month with a card, $1 for 7 days without. A default Sprite is 8 CPUs, 8 GB RAM, 100 GB disk. [Overview](https://docs.fly.io/sprites/sprites-2/overview), [Free plan](https://docs.fly.io/about/free-plan) | contradicted |
| Cost | Awake: $0.0385 per CPU-hour and $0.021875 per GB-hour of memory used. Asleep: storage only, $0.02 per GB-month. [Pricing](https://docs.fly.io/sprites/sprites-2/overview) | documented |

## For part 6: the vault lifecycle

A `200` answer can still carry `{"type":"error"}` on one of its lines.

Once, with an admin token:

1. Create `bg-v-template` with `"labels":["blackglass-vault"]` and
   `"config":{"idle_timeout_ms":2400000}`. Install the vault and model, and register the `http`
   service.
2. `POST /v1/sprites/bg-v-template/checkpoint` `{"id":"v1"}`.
3. Set the deny-all rules on the template.
4. `POST /v1/service-grants` `{"id":"vault-public","service_name":"http",
   "source":{"labels_all":["sprite_public_internet"]},"target":{"labels_all":["blackglass-vault"]}}`.
   This opens the template's address too; it has no token and no data.

`VaultManager.create(session_id)`, with `NAME` = `bg-v-s-` and 16 hex digits:

1. `POST /v1/sprites/bg-v-template/fork` `{"id":"v1","new_sprite_name":"NAME"}`.
2. `GET /v1/sprites/NAME/policy/network`. Destroy the copy unless it is exactly deny-all.
3. `PUT /v1/sprites/NAME/services/http` with `endpoint`, `process` (`argv`, and `env` holding
   `VAULT_BROKER_TOKEN`) and `restart`.
4. `POST /v1/sprites/NAME/start`.
5. Poll `GET /v1/sprites/NAME/services/http` until `data.runtime.ready`. `data.public_url` is the
   vault's `base_url`.

Destroy: `DELETE /v1/sprites/NAME` (`404` means already gone). List: `GET /v1/sprites?prefix=bg-v-s-`,
following `next_continuation_token`; `created_at` gives a vault's age.

The broker's token, from `POST /v1/tokens`, to be confirmed by `lifecycle`:

```json
{"ttl": 2592000, "name_prefix": "bg-v-",
 "sprites": {"bg-v-template": ["read", "fork"],
             "*": ["read", "create", "start", "destroy", "services"]}}
```

It cannot change network rules (`update`) or URL settings. Whoever steals it can still do harm: it
can delete the template, which shares the prefix, create a Sprite that is not sealed, and choose
the program a vault runs.

## Running the checks

1. Sign up at Fly.io and add a card, for $5 of usage a month.
2. In the dashboard, open `fly.io/dashboard/ORG/sprites/tokens` and create a token with no expiry
   and no restrictions, because the checks read organization-wide permissions. Delete it when
   you are done.
3. Give it to your shell without putting it in history or a file:

   ```sh
   read -rs SPRITES_TOKEN && export SPRITES_TOKEN
   ```

4. Run everything, or one check:

   ```sh
   uv run python -m scripts.fly all
   uv run python -m scripts.fly sealed
   ```

It prints what it will create and asks first (`--yes` skips that), holds at most two Sprites, all
named `blackglass-check-*`, and deletes them at the end, also after a failure or Ctrl-C. It never
deletes anything it did not create. If Fly.io never confirms creating something, cleanup looks for
it for a minute and then names it. Cleanup starts by naming what it has to remove and ends
after about 5 minutes, whatever Fly.io answers. If it is killed outright, the next run names what is left.

| Check | A PASS means |
| --- | --- |
| `sealed` | From a copy, the drill's two attempts and DNS all fail, the same probe got out before the rules, and the copy cannot remove them |
| `reachable` | A private copy opens without a Fly.io login once granted, accepts a form post and receives exactly the bearer token sent |
| `separate` | A copy cannot reach another Sprite, use a connector or create a Sprite, and no grant or connector policy in the organization admits a real vault |
| `lifecycle` | Fork, token, start and destroy work, with timings, also with the narrow token, which is refused what it should not do |
| `sleep` | An unused copy kept its process and its clock was right on waking. A FAIL here is expected if Fly warm-stops it; `sleep/long-timeout` checks the fix. It waits about 6 minutes |
| `speed` | Qwen3.5 4B (4-bit, llama.cpp) answered about a page in 40 seconds or less on a fresh sealed copy, once loaded. It downloads 3 GB into a Sprite |

UNKNOWN means the check could not prove either answer, and says why. The exit status is 0 if all
passed, 1 after any FAIL, otherwise 2.

## Changes the design needs

Most serious first.

1. **The network rules are not the whole seal.** They govern connections to the internet. A service
   grant (which can also allow `sprite.create` or `sprite.exec`) or a connector is a separate permission, and the docs say the Fly private network connector
   ignores the rules. Whether the rules cover the connector gateway and grants is unclear. So the
   organization must have no connector that admits a vault (no "allow all sprites", no matching
   label or name prefix) and no grant with a vault's label as its source. Run `separate` again
   whenever either changes.
2. **An employee's browser cannot open a new vault.** A copy's URL is private, and only
   organization admins get in. Changing that needs organization admin rights, which the broker
   should not hold. Instead, create one service grant from `sprite_public_internet` to the
   template's label, once. Every copy carries the label, so it opens at its long address,
   `https://http--NAME--default--ORG.sprites.app/`.
3. **A sleeping Sprite can lose everything in memory.** A Sprite sleeps 30 seconds after its last
   request, and background tasks do not keep it awake. The broker would fall asleep and stop
   watching its vaults: set `"auto_idle": false` on it. A vault with network rules may then be
   warm-stopped, which ends its process and loses the document and map. A suspended one may have
   its memory, document included, saved to Fly's storage. Set `"idle_timeout_ms": 2400000` (40 minutes)
   on the template; copies inherit it.
4. **The isolation drill reports "not blocked" on a sealed vault** (confirmed). Ports 443 and 80
   pass through a Fly proxy that applies the rules, so the TCP connection to `1.1.1.1:443` opens
   even though nothing gets through. The drill in `vault/src/vault/drill/` counts any opened
   connection as not blocked. The drill and `docs/contract.md` have to require an answer instead.
5. **The Free plan is too small for more than one session.** It allows 3 Sprites in all: broker,
   template and one vault. A broker that never sleeps is billed all month, and at $0.021875 per
   GB-hour it passes the $5 allowance if its VM uses more than about 0.3 GB. Passing $5 moves the
   organization to Developer and bills the whole month.
6. **A session ID does not fit in a Sprite name.** The long address puts name and organization in
   one DNS label, which DNS limits to 63 characters. Use `bg-v-s-` and 16 hex digits of the session
   ID, and call the template `bg-v-template`, so that a list by `bg-v-s-` never includes it.
7. **Sprites 2 runs only in Virginia**, and Fly says it is not yet covered by its SOC 2 report or
   EU data processing terms. That matters for real client files, not for the demo's made-up ones.
